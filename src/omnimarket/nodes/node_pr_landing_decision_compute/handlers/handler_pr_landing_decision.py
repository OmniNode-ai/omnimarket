# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerPrLandingDecision: one tick of the landing controller, as a pure function.

Definition-B compute: ``handle(request: ModelLandingFacts) -> ModelLandingDecision``.
No clock (``observed_at`` is the snapshot's time), no I/O, no model, no envelope.
The same facts give byte-identical decisions in any input order.

The rules are the ``LandingController.tla`` model's controller actions (the
drain T3 model-before-build prerequisite), in the order one tick applies them:

1. The runtime token is freed first when its holder left (R6, ``TokenFree``).
2. Result files are read (``RecordResult``): a revoked lease id is discarded
   (S12); ``fix_submitted`` is verified against push evidence matched to
   GitHub's ref updates, never ancestry (R1, S16, S17); an invalid result is a
   violation and escalates.
3. Every lease is observed (``ObserveHead``), revoked when its repo drains with
   no result (``Revoke``), killed after its deadline, its post-result grace or
   its revocation (``Kill``), marked stuck when a kill did not take, and
   released only when the group probe and the tag scan are both empty
   (``ConfirmTerminated``, R7, P8). An unknown probe is alive.
4. A draining repo goes observe-only only with no lease in it (P7).
5. Rebuild records advance (R2): acknowledged, succeeded when a companion
   carrying the key exists in any state (finding LC-F1), failed, retried with
   the same key after the backoff, parked exhausted, redelivered when no
   delivery was recorded (S19, S20).
6. Companions, before any other selection (R2 rules 1 to 5), then uncovered
   members (``CoverRequest``).
7. Shared causes, before any per-PR dispatch: a park ends at its time or on
   a RELEASE row; a verified fix PR that merged gets one rerun per member head,
   and the members' next grade ends the attempt. Red PRs in one repo sharing a
   (check, failure signature) form a cluster (3 members, 2 under the landing
   floor), largest first, absorbing clusters mostly inside an earlier cause; a
   parked PR no cluster covers is a cause of one. Causes dispatch in floor,
   size and key order under the cause caps, inside the pool, with a two-attempt
   budget per park episode. The default ladder for a spent budget: one more
   attempt by the strongest engine with a diagnosis brief, then a park with one
   ticket and no operator question; the park ends when the repo's base head
   moves (one more diagnosis attempt) or on a RELEASE row. Only a cause whose
   worker returned a decision, approval or credential blocker asks the operator,
   once, and its park ends on the RELEASE row alone.
8. Product PRs: a shared-red cause PR first (R4), chain roots only (R3), update-branch
   once per head, and a red head once per base head (a typed
   no-new-commits response permits one same-head retry after backoff), a head
   held at BLOCKED only by stale cancelled check copies refreshed once per
   head and at most ``max_stale_refreshes`` times per PR (then DEGRADED, no
   worker), blocked-outcome suppression by fingerprint (R8), one rerun per
   head (R5), plus one per member head/check/green external verdict,
   the escalation ladder and parking (R1, one confirmed block or two bare
   blocks at the same head and red set), the token (R6), pinned merge under a
   live lease (``PinMerge``), and dispatch in priority order (R4) under the
   worker pool, the per-repo cap, the load pause and the available engines
   (D5). No per-PR worker is dispatched for a member of a cause that holds a
   live lease or an open fix PR, or a park an owner's CLAIM covers; a park
   alone releases its members to per-PR dispatch (the fallback).

Gates are named: every gated open PR is listed with its ``gate_reasons``, and
every open, green, CLEAN PR left with no merge on its head carries one named
reason (a suspension, a collaborator, an open parent, a lease, a companion, the
token); a tick that leaves one with neither raises ``LandingCoverageError``. A
gate whose every reason's premise is a red head is released on a green, CLEAN
head once older than ``stale_gate_seconds``, so the head takes the merge path.

A fixer HOLD (a repo, or all) dispatches no worker in its scope and revokes
every live lease there through the kill sequence; merges, reruns and branch
updates go on.

Actions for an observe-only repo are returned in ``observed_actions`` and never
performed; no worker is dispatched in a draining repo.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import cache
from typing import Final

from omnimarket.handlers.binding_verdict_reading import refused_bindings
from omnimarket.handlers.cause_signature import (
    CAUSE_PREFIX,
    UNREAD,
    cause_key,
    normalize_signature,
)
from omnimarket.models.model_downstream_gate import EnumDownstreamGateVerdict
from omnimarket.models.model_landing_review import (
    EnumReviewGateVerdict,
)
from omnimarket.models.model_priority_rules import ModelPriorityRules
from omnimarket.models.model_review_status import EnumReviewStatusVerdict
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_lane_priority import (
    load_priority_rules,
)
from omnimarket.nodes.node_lane_model_policy_compute.handlers.handler_lane_model_policy import (
    resolve_lane_model,
)
from omnimarket.nodes.node_pr_landing_decision_compute.adapters.lease_table_adapter import (
    LandingLeaseBridge,
    LeaseTableAdapterError,
    landing_from_table,
)
from omnimarket.nodes.node_pr_landing_decision_compute.downstream_gate import (
    SKIP_FOR_DOWNSTREAM,
    read_downstream_gate,
)
from omnimarket.nodes.node_pr_landing_decision_compute.lab_check import (
    SKIP_FOR_VERDICT,
    read_lab_check,
)
from omnimarket.nodes.node_pr_landing_decision_compute.lab_line_gate import (
    EnumLabLineVerdict,
    read_lab_line_gate,
)
from omnimarket.nodes.node_pr_landing_decision_compute.merged_tree_gate import (
    SKIP_FOR_MERGED_TREE,
    EnumMergedTreeVerdict,
    read_merged_tree_gate,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    BLOCKED_OUTCOMES,
    CAUSE_EXCLUDED_SUSPENSIONS,
    OPERATOR_NEED_BLOCKERS,
    RERUNNABLE_RED_CLASSES,
    STALE_WHEN_GREEN_GATE_REASONS,
    EnumLandingActionKind,
    EnumLandingBriefClass,
    EnumLandingCi,
    EnumLandingCompanionVerdict,
    EnumLandingDegradedReason,
    EnumLandingEngine,
    EnumLandingExternalBlockerKind,
    EnumLandingLandSkipReason,
    EnumLandingMemberEligibility,
    EnumLandingMemberPosition,
    EnumLandingMergeState,
    EnumLandingOutcome,
    EnumLandingOutcomeReason,
    EnumLandingPrState,
    EnumLandingPushMode,
    EnumLandingRebuildStatus,
    EnumLandingRedClass,
    EnumLandingRefUpdateKind,
    EnumLandingResultKind,
    EnumLandingSuspension,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    BRIEF_INSTRUCTIONS,
    ModelLandingAction,
    ModelLandingBlockedHold,
    ModelLandingCauseBrief,
    ModelLandingCompanionVerdictRow,
    ModelLandingDecision,
    ModelLandingDegraded,
    ModelLandingGateRow,
    ModelLandingLandSkip,
    ModelLandingNonRequiredRed,
    ModelLandingRecordedOutcome,
    ModelLandingRequiredUnread,
    ModelLandingViolation,
    ModelLandingWorkerBrief,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_exhaustion_owner import (
    ModelLandingExhaustionOwner,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    FIXER_HOLD_ALL,
    ModelLandingBlockerRef,
    ModelLandingCauseEscalation,
    ModelLandingCompanionFacts,
    ModelLandingFacts,
    ModelLandingPrFacts,
    ModelLandingRefUpdate,
    ModelLandingRepoChecks,
    ModelLandingRerunRun,
    ModelLandingSharedCheckVerdict,
    ModelLandingWorkerResult,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_lab_check import (
    EnumLabCheckVerdict,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_liveness import (
    EnumLivenessRead,
    ModelLandingLivenessUnread,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_state import (
    ModelLandingCauseAttempt,
    ModelLandingCausePair,
    ModelLandingCauseRecord,
    ModelLandingControllerState,
    ModelLandingEligibilityRerun,
    ModelLandingLease,
    ModelLandingMemberRef,
    ModelLandingPrRecord,
    ModelLandingRebuildRecord,
    ModelLandingUncovered,
    ModelLandingVerdictRerun,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_upstream_hold import (
    ModelLandingUpstreamHold,
)
from omnimarket.nodes.node_pr_landing_decision_compute.required_scope import (
    scope_to_required,
)
from omnimarket.nodes.node_pr_landing_decision_compute.review_gate import (
    SKIP_FOR_REVIEW,
    SKIP_FOR_REVIEW_STATUS,
    read_review_gate,
    read_review_status_gate,
)

_INVALID_REASON: dict[EnumLandingResultKind, EnumLandingOutcomeReason] = {
    EnumLandingResultKind.WAITING_CI: EnumLandingOutcomeReason.WAITING_CI,
    EnumLandingResultKind.WAITING_ORDER: EnumLandingOutcomeReason.WAITING_ORDER,
    EnumLandingResultKind.REPORT_ONLY: EnumLandingOutcomeReason.REPORT_ONLY,
    EnumLandingResultKind.BLOCKED: EnumLandingOutcomeReason.BARE_BLOCKED,
    EnumLandingResultKind.UNPARSEABLE: EnumLandingOutcomeReason.UNPARSEABLE,
}
_CAUSE_RESULT_KINDS: frozenset[EnumLandingResultKind] = frozenset(
    {
        EnumLandingResultKind.CAUSE_FIX_SUBMITTED,
        EnumLandingResultKind.CAUSE_NOT_SHARED,
    }
)


def is_cause(subject: str) -> bool:
    """Whether a subject is a cause key rather than a PR."""
    return subject.startswith(CAUSE_PREFIX)


def repo_of(subject: str) -> str:
    """The ``owner/name`` of a ``repo#pr`` subject or a cause key (a repo is itself)."""
    if is_cause(subject):
        return subject[len(CAUSE_PREFIX) :].rsplit(":", 1)[0]
    return subject.split("#", 1)[0]


def rebuild_key(target_repo: str, members: tuple[ModelLandingMemberRef, ...]) -> str:
    """The idempotency key K: target repo plus the sorted membership fingerprint (R2)."""
    lines = sorted(f"{m.pr}@{m.head_sha}" for m in members)
    text = "\n".join([target_repo, *lines])
    return hashlib.sha256(text.encode()).hexdigest()


def blocker_fingerprint(refs: tuple[ModelLandingBlockerRef, ...]) -> str:
    """The hash of the sorted blocker refs, each with its state and head (R8)."""
    lines = sorted(f"{r.ref}|{r.state}|{r.head_sha or ''}" for r in refs)
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


@dataclass(frozen=True)
class _Subject:
    """GitHub truth for whatever a worker was sent to: a PR or a companion."""

    head_sha: str
    state: EnumLandingPrState
    ref_updates: tuple[ModelLandingRefUpdate, ...]
    rerun_runs: tuple[ModelLandingRerunRun, ...]
    auto_merge_head: str | None


def _subject_of(
    pr: ModelLandingPrFacts | None, comp: ModelLandingCompanionFacts | None
) -> _Subject | None:
    if pr is not None:
        return _Subject(
            pr.head_sha, pr.state, pr.ref_updates, pr.rerun_runs, pr.auto_merge_head
        )
    if comp is not None:
        return _Subject(
            comp.head_sha, comp.state, comp.ref_updates, comp.rerun_runs, None
        )
    return None


@dataclass
class _Tick:
    """The mutable working copy of one tick; turned into the decision at the end."""

    facts: ModelLandingFacts
    now: datetime
    prs: dict[str, ModelLandingPrFacts]
    comps: dict[str, ModelLandingCompanionFacts]
    leases: dict[str, ModelLandingLease]
    records: dict[str, ModelLandingPrRecord]
    rebuilds: dict[str, ModelLandingRebuildRecord]
    uncovered: dict[str, ModelLandingUncovered]
    bridge: LandingLeaseBridge
    draining: set[str]
    observe: set[str]
    token: str | None
    close_requested: set[str]
    causes: dict[str, ModelLandingCauseRecord] = field(default_factory=dict)
    hold: set[str] = field(default_factory=set)
    hold_released: set[str] = field(default_factory=set)
    formed: set[str] = field(default_factory=set)
    suppressed: set[str] = field(default_factory=set)
    elig_reruns: list[ModelLandingEligibilityRerun] = field(default_factory=list)
    actions: list[ModelLandingAction] = field(default_factory=list)
    observed: list[ModelLandingAction] = field(default_factory=list)
    recorded: list[ModelLandingRecordedOutcome] = field(default_factory=list)
    degraded: list[ModelLandingDegraded] = field(default_factory=list)
    violations: list[ModelLandingViolation] = field(default_factory=list)
    verdicts: list[ModelLandingCompanionVerdictRow] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)
    closing: set[str] = field(default_factory=set)
    close_next: set[str] = field(default_factory=set)
    suspensions: dict[str, tuple[EnumLandingSuspension, ...]] = field(
        default_factory=dict
    )
    released: set[str] = field(default_factory=set)
    lease_ended: set[str] = field(default_factory=set)
    skips: dict[str, EnumLandingLandSkipReason] = field(default_factory=dict)
    liveness_files: dict[str, tuple[str, ...]] = field(default_factory=dict)
    non_required_red: tuple[ModelLandingNonRequiredRed, ...] = ()
    required_unread: tuple[ModelLandingRequiredUnread, ...] = ()
    blocked_holds: list[ModelLandingBlockedHold] = field(default_factory=list)

    def lifted(self, lease: ModelLandingLease) -> ModelLandingLease:
        """The lease payload with its deadline, revoked flag and recorded result read from the lease table.

        The table owns those three fields (OMN-24484): the handler keeps the payload only for
        what the table cannot express, and never writes them itself.
        """
        return self.bridge.lifted(lease)

    def emit(self, action: ModelLandingAction) -> None:
        if repo_of(action.subject) in self.observe:
            self.observed.append(action)
        else:
            self.actions.append(action)

    def record_of(self, pr: str) -> ModelLandingPrRecord:
        return self.records.get(pr) or ModelLandingPrRecord(pr=pr)

    def put_record(self, pr: str, **update: object) -> ModelLandingPrRecord:
        rec = self.record_of(pr).model_copy(update=update)
        self.records[pr] = rec
        return rec

    def subject(self, pr: str) -> _Subject | None:
        return _subject_of(self.prs.get(pr), self.comps.get(pr))

    def fingerprint(self, pr: str) -> str:
        facts = self.prs.get(pr)
        return blocker_fingerprint(facts.blocker_refs) if facts is not None else ""

    def held(self, repo: str, pr: str | None = None) -> bool:
        """Under a fixer HOLD: no dispatch, and every live lease is revoked.

        A scoped RELEASE lifts the PR it names (``pr`` as ``repo#n``) and nothing else.
        """
        if pr is not None and pr in self.hold_released:
            return False
        return FIXER_HOLD_ALL in self.hold or repo in self.hold


# ---------------------------------------------------------------- escalation
def _accountable_owner(
    t: _Tick, previous: ModelLandingExhaustionOwner | None
) -> ModelLandingExhaustionOwner:
    """Keep explicit accountability; an ended claimant returns to policy."""
    if previous is not None and previous.source != "claim":
        return previous
    return t.facts.policy.exhaustion_owner


def _escalate(t: _Tick, pr: str, *, spend_ladder: bool = False) -> None:
    """One step up the R1 ladder; the third failure on one head parks the PR.

    ``spend_ladder`` takes every rung left, so the head parks now and its park names an owner.
    """
    rec = t.record_of(pr)
    rungs = len(t.facts.policy.engine_ladder)
    ladder = max(rec.ladder_index + 1, rungs if spend_ladder else 0)
    update: dict[str, object] = {"ladder_index": ladder, "awaiting_head": None}
    subject = t.subject(pr)
    if ladder >= rungs and subject is not None:
        update["parked_head"] = subject.head_sha
        update["parked_fingerprint"] = t.fingerprint(pr)
        update["exhaustion_owner"] = _accountable_owner(t, rec.exhaustion_owner)
    t.put_record(pr, **update)


def _record(
    t: _Tick,
    pr: str,
    lease_id: int | None,
    outcome: EnumLandingOutcome,
    reason: EnumLandingOutcomeReason = EnumLandingOutcomeReason.NONE,
    owner: str | None = None,
) -> None:
    fp = t.fingerprint(pr)
    t.put_record(pr, outcome=outcome, reason=reason, blocker_fingerprint=fp)
    t.recorded.append(
        ModelLandingRecordedOutcome(
            pr=pr,
            lease_id=lease_id,
            outcome=outcome,
            reason=reason,
            blocker_fingerprint=fp,
            owner=owner,
        )
    )


# ------------------------------------------------------------------- results
def _verify_fix(
    lease: ModelLandingLease, result: ModelLandingWorkerResult, subj: _Subject
) -> EnumLandingOutcomeReason:
    """R1: a fix_submitted is verified against the authorized branch update.

    Returns ``none`` when it verifies, else the invalid reason.
    """
    head = result.head_sha
    if head is None or head != subj.head_sha:
        return EnumLandingOutcomeReason.HEAD_MISMATCH
    evidence = result.push_evidence
    if not evidence:
        if result.rerun_run_id is not None:
            ok = any(
                run.run_id == result.rerun_run_id
                and run.head_sha == head
                and run.created_at > lease.dispatched_at
                for run in subj.rerun_runs
            )
            # a rerun names a run created after dispatch on the unchanged head
            if ok and head == lease.dispatch_head:
                return EnumLandingOutcomeReason.NONE
            return EnumLandingOutcomeReason.MISSING_EVIDENCE
        if head == lease.dispatch_head:
            return EnumLandingOutcomeReason.MISSING_EVIDENCE
        return EnumLandingOutcomeReason.UNAUTHORIZED_REWRITE
    bad = EnumLandingOutcomeReason.UNAUTHORIZED_REWRITE
    if evidence[0].expected_old_head not in lease.seen_heads:
        return bad
    for index, entry in enumerate(evidence):
        if (
            entry.mode is EnumLandingPushMode.BARE_FORCE
            or entry.expected_old_head is None
        ):
            return bad
        if (
            index + 1 < len(evidence)
            and evidence[index + 1].expected_old_head != entry.new_head
        ):
            return bad
        want = (
            EnumLandingRefUpdateKind.FORCE_PUSH
            if entry.mode is EnumLandingPushMode.FORCE_WITH_LEASE
            else EnumLandingRefUpdateKind.FAST_FORWARD
        )
        matched = any(
            update.before_sha == entry.expected_old_head
            and update.after_sha == entry.new_head
            and update.kind is want
            and update.at > lease.dispatched_at
            for update in subj.ref_updates
        )
        if not matched:
            return bad
    if evidence[-1].new_head != head:
        return bad
    return EnumLandingOutcomeReason.NONE


# A head with no blocked result behind it: what a park end and any other result write.
_NO_BLOCKED: Final[dict[str, object]] = {
    "blocked_head": None,
    "blocked_red_checks": (),
    "blocked_reason": "",
    "blocked_signatures": (),
}


def _read_result(t: _Tick, result: ModelLandingWorkerResult) -> None:
    lease = next(
        (le for le in t.leases.values() if le.lease_id == result.lease_id), None
    )
    discard = ModelLandingAction(
        kind=EnumLandingActionKind.DISCARD_RESULT,
        subject=result.pr,
        lease_id=result.lease_id,
    )
    # The reducer decides whether a worker result is taken: a revoked, unknown, already
    # recorded or foreign-subject lease number is refused and the result discarded.
    if not t.bridge.record_result(result.pr, result.lease_id, t.now, result.kind.value):
        t.emit(discard)
        return
    if (
        lease is None
    ):  # the reducer took a result no live lease carries: the table and the state differ
        raise LandingLeaseTableError(
            f"lease {result.lease_id} is in the lease table and not in the state"
        )
    if is_cause(lease.pr):
        _read_cause_result(t, lease, result)
        return
    pr = lease.pr
    subj = t.subject(pr)
    kind = result.kind
    reason = EnumLandingOutcomeReason.NONE
    outcome = EnumLandingOutcome.INVALID
    if kind in _INVALID_REASON:
        reason = _INVALID_REASON[kind]
    elif subj is None:
        reason = EnumLandingOutcomeReason.UNVERIFIED_CLAIM
    elif kind is EnumLandingResultKind.MERGED:
        if subj.state is EnumLandingPrState.MERGED:
            outcome = EnumLandingOutcome.MERGED
        else:
            reason = EnumLandingOutcomeReason.UNVERIFIED_CLAIM
    elif kind is EnumLandingResultKind.ARMED:
        if (
            subj.state is EnumLandingPrState.OPEN
            and subj.auto_merge_head == subj.head_sha
        ):
            outcome = EnumLandingOutcome.ARMED
        else:
            reason = EnumLandingOutcomeReason.UNVERIFIED_CLAIM
    elif kind is EnumLandingResultKind.EXTERNAL_BLOCKER:
        if result.blocker_kind is not None and result.blocker_ref:
            outcome = EnumLandingOutcome.EXTERNAL_BLOCKER
        else:
            reason = EnumLandingOutcomeReason.BARE_BLOCKED
    elif kind in _CAUSE_RESULT_KINDS:  # a cause result from a per-PR worker
        reason = EnumLandingOutcomeReason.UNVERIFIED_CLAIM
    else:  # fix_submitted
        reason = _verify_fix(lease, result, subj)
        if reason is EnumLandingOutcomeReason.NONE:
            outcome = EnumLandingOutcome.FIX_SUBMITTED
    _record(t, pr, lease.lease_id, outcome, reason)
    hold = _upstream_hold_of(t, pr, result, outcome)
    if hold is not None:
        t.put_record(pr, upstream_hold=hold)
    else:
        p = t.prs.get(pr)
        if p is None or not _upstream_hold_stands(t, p):
            t.put_record(pr, upstream_hold=None)
    if reason is not EnumLandingOutcomeReason.BARE_BLOCKED:
        t.put_record(pr, **_NO_BLOCKED)
    if outcome is EnumLandingOutcome.FIX_SUBMITTED:
        t.put_record(
            pr,
            awaiting_head=result.head_sha,
            attempt_red_checks=lease.dispatch_red_checks,
        )
    elif outcome is EnumLandingOutcome.INVALID:
        t.violations.append(
            ModelLandingViolation(pr=pr, lease_id=lease.lease_id, reason=reason)
        )
        if reason is EnumLandingOutcomeReason.BARE_BLOCKED:
            _read_blocked(t, lease, result)
        else:
            _escalate(t, pr)


def _read_blocked(
    t: _Tick, lease: ModelLandingLease, result: ModelLandingWorkerResult
) -> None:
    """Park confirmed work once. A bare block still gets one more attempt.

    Some readers retain the worker's head but drop its reason. In that case
    require a known set of required failures on the head the worker named.
    A malformed external blocker is not a worker's blocked judgement.
    """
    pr, head = lease.pr, lease.dispatch_head
    red = tuple(sorted(set(lease.dispatch_red_checks)))
    p = t.prs.get(pr)
    rec = t.record_of(pr)
    again = rec.blocked_head == head and rec.blocked_red_checks == red
    reason = ""
    signatures: tuple[tuple[str, str], ...] = ()
    if (
        result.kind is EnumLandingResultKind.BLOCKED
        and p is not None
        and p.head_sha == head
        and result.head_sha in (None, head)
        and p.ci is EnumLandingCi.RED
        and set(p.red_checks) == set(red)
    ):
        reason = (result.reason or "").strip()
        if not reason and result.head_sha and red and p.required_contexts:
            reason = "required_checks"
        if reason:
            # A summary can explain a block even when it cannot group PRs into a cause.
            signatures = tuple(
                (check, sig)
                for check in red
                if (sig := normalize_signature(check, p.red_annotations.get(check)))
                != UNREAD
            )
    park = bool(reason) or again
    reason = reason or EnumLandingOutcomeReason.BARE_BLOCKED.value
    t.put_record(
        pr,
        blocked_head=head,
        blocked_red_checks=red,
        blocked_reason=reason,
        blocked_signatures=signatures,
    )
    _escalate(t, pr, spend_ladder=park)
    if park:
        t.blocked_holds.append(
            ModelLandingBlockedHold(pr=pr, head_sha=head, red_checks=red, reason=reason)
        )


def _blocked_reds_changed(rec: ModelLandingPrRecord, p: ModelLandingPrFacts) -> bool:
    """An unread annotation is not evidence that the failure changed."""
    if rec.blocked_head != p.head_sha or p.ci is not EnumLandingCi.RED:
        return False
    return set(rec.blocked_red_checks) != set(p.red_checks) or any(
        normalize_signature(check, p.red_annotations.get(check)) not in (UNREAD, old)
        for check, old in rec.blocked_signatures
    )


# -------------------------------------------------------------------- leases
def _kill(t: _Tick, lease: ModelLandingLease) -> ModelLandingLease:
    """Run the kill sequence; a kill already sent that did not take is stuck (R7)."""
    t.emit(
        ModelLandingAction(
            kind=EnumLandingActionKind.KILL_WORKER,
            subject=lease.pr,
            lease_id=lease.lease_id,
        )
    )
    if lease.kill_sent_tick is None:
        return lease.model_copy(update={"kill_sent_tick": t.facts.tick})
    t.degraded.append(
        ModelLandingDegraded(
            reason=EnumLandingDegradedReason.LEASE_STUCK,
            subject=f"{lease.pr} lease {lease.lease_id}",
        )
    )
    return lease.model_copy(update={"stuck": True})


def _observe_lease(t: _Tick, lease: ModelLandingLease) -> None:
    pr = lease.pr
    subj = t.subject(pr)
    if subj is not None and subj.head_sha != lease.last_seen_head:
        heads = lease.seen_heads
        if subj.head_sha not in heads:
            heads = (*heads, subj.head_sha)
        lease = lease.model_copy(
            update={"last_seen_head": subj.head_sha, "seen_heads": heads}
        )
    probe = next((p for p in t.facts.probes if p.lease_id == lease.lease_id), None)
    alive = probe is None or probe.group_alive or probe.tagged_alive
    if not alive:
        ended = t.lifted(lease)  # read before the release removes the table's row
        t.bridge.release(pr, lease.lease_id, t.now)
        del t.leases[pr]
        t.lease_ended.add(pr)
        if is_cause(pr):
            _cause_lease_ended(t, ended)
            return
        if ended.result_recorded_at is None:
            if ended.revoked:
                why = EnumLandingOutcomeReason.REVOKED
            elif t.now >= ended.deadline_at:
                why = EnumLandingOutcomeReason.DEADLINE
            else:
                why = EnumLandingOutcomeReason.EXITED
            _record(t, pr, lease.lease_id, EnumLandingOutcome.TIMED_OUT, why)
            if not ended.revoked:
                _escalate(t, pr)
        return
    view = t.lifted(lease)
    if (
        (repo_of(pr) in t.draining or t.held(repo_of(pr), pr))
        and view.result_recorded_at is None
        and not view.revoked
    ):
        t.bridge.revoke(pr, lease.lease_id, t.now)
        view = t.lifted(lease)
    grace = timedelta(seconds=t.facts.policy.exit_grace_seconds)
    due = (
        view.revoked
        or t.now >= view.deadline_at
        or (
            view.result_recorded_at is not None
            and t.now >= view.result_recorded_at + grace
        )
    )
    if due:
        lease = _kill(t, lease)
    t.leases[pr] = lease


def _drain(t: _Tick) -> None:
    """P7: observe-only only for a draining repo with no lease left in it."""
    for repo in sorted(t.draining - t.observe):
        if any(repo_of(pr) == repo for pr in t.leases):
            t.refused.append(repo)
            continue
        t.emit(
            ModelLandingAction(kind=EnumLandingActionKind.OBSERVE_ONLY, subject=repo)
        )
        t.observe.add(repo)


# ------------------------------------------------------------------ rebuilds
def _deliver(t: _Tick, rec: ModelLandingRebuildRecord) -> None:
    t.emit(
        ModelLandingAction(
            kind=EnumLandingActionKind.COMPANION_REBUILD,
            subject=rec.old_companion or rec.target_repo,
            rebuild_key=rec.key,
            target_repo=rec.target_repo,
            members=rec.members,
        )
    )


def _exhausted(t: _Tick, rec: ModelLandingRebuildRecord) -> None:
    t.degraded.append(
        ModelLandingDegraded(
            reason=EnumLandingDegradedReason.REBUILD_EXHAUSTED,
            subject=f"{rec.old_companion or rec.target_repo} {rec.key}",
        )
    )


def _fail(t: _Tick, rec: ModelLandingRebuildRecord) -> ModelLandingRebuildRecord:
    policy = t.facts.policy
    if rec.attempts >= policy.max_rebuild_attempts:
        rec = rec.model_copy(update={"status": EnumLandingRebuildStatus.EXHAUSTED})
        _exhausted(t, rec)
        return rec
    backoff = policy.rebuild_backoff_ticks
    wait = backoff[min(rec.attempts - 1, len(backoff) - 1)]
    return rec.model_copy(
        update={
            "status": EnumLandingRebuildStatus.FAILED,
            "next_retry_tick": t.facts.tick + wait,
        }
    )


def _rearm(
    t: _Tick, rec: ModelLandingRebuildRecord, **update: object
) -> ModelLandingRebuildRecord:
    rec = rec.model_copy(
        update={
            "status": EnumLandingRebuildStatus.PENDING,
            "delivered_tick": None,
            "run_id": None,
            "next_retry_tick": None,
            **update,
        }
    )
    _deliver(t, rec)
    return rec


def _advance_rebuilds(t: _Tick) -> None:
    """R2: pending, succeeded, failed, retried, parked; written ahead of delivery."""
    tick = t.facts.tick
    acks = {a.key: a.run_id for a in t.facts.rebuild_acks}
    failures = set(t.facts.producer_failures)
    carriers = {c.rebuild_key: c.pr for c in t.comps.values() if c.rebuild_key}
    for key in sorted(t.rebuilds):
        rec = t.rebuilds[key]
        status = rec.status
        if status is EnumLandingRebuildStatus.PENDING:
            if key in acks and rec.delivered_tick is None:
                rec = rec.model_copy(
                    update={"delivered_tick": tick, "run_id": acks[key]}
                )
            if key in carriers:  # any state: model finding LC-F1
                rec = rec.model_copy(
                    update={
                        "status": EnumLandingRebuildStatus.SUCCEEDED,
                        "replacement": carriers[key],
                    }
                )
            elif key in failures:
                rec = _fail(t, rec)
            elif rec.delivered_tick is None:
                _deliver(t, rec)  # a crash lost the delivery: redeliver K (S19, S20)
            elif tick - rec.delivered_tick >= t.facts.policy.rebuild_visibility_ticks:
                rec = _fail(t, rec)
        elif status is EnumLandingRebuildStatus.FAILED:
            if rec.next_retry_tick is not None and tick >= rec.next_retry_tick:
                rec = _rearm(t, rec, attempts=rec.attempts + 1)
        elif status is EnumLandingRebuildStatus.EXHAUSTED:
            if t.facts.producer_release != rec.producer_release:
                rec = _rearm(
                    t, rec, attempts=1, producer_release=t.facts.producer_release
                )
            else:
                _exhausted(t, rec)
        t.rebuilds[key] = rec


def _eligibility_reruns(t: _Tick) -> None:
    """S6: each member of a companion the controller merged is rerun whole once."""
    for owed in sorted(
        t.facts.state.eligibility_reruns, key=lambda e: (e.pr, e.companion)
    ):
        comp = t.comps.get(owed.companion)
        member = t.prs.get(owed.pr)
        if (
            comp is not None
            and comp.state is EnumLandingPrState.MERGED
            and member is not None
            and member.state is EnumLandingPrState.OPEN
            and not member.collaborator
        ):
            t.emit(
                ModelLandingAction(
                    kind=EnumLandingActionKind.ELIGIBILITY_RERUN, subject=owed.pr
                )
            )


# ------------------------------------------------------------------ dispatch
def _allowed_worker_engine(
    requested: EnumLandingEngine, available: set[EnumLandingEngine]
) -> EnumLandingEngine | None:
    if requested is EnumLandingEngine.CODEX_HIGH:
        return None  # Codex reviews and never works a lane (operator ruling 2026-11-05); a recorded rung of it is skipped
    decision = resolve_lane_model(
        requested_engine=requested.value, lane_kind="landing-worker"
    )
    if decision.model is None or decision.engine != "claude":
        return None
    engine = EnumLandingEngine(f"claude_{decision.model}")
    return engine if engine in available else None


def _try_dispatch(
    t: _Tick,
    subject: str,
    brief_class: EnumLandingBriefClass,
    head: str,
    red_checks: tuple[str, ...],
) -> bool:
    """Dispatch one worker, when the pool, the load and the engines allow (D5, P7)."""
    policy = t.facts.policy
    repo = repo_of(subject)
    if repo in t.draining or t.held(repo, subject) or subject in t.leases:
        return False
    if _bus_owned(t, subject):
        return False
    target = t.prs.get(subject)
    if target is not None and _has_open_pr_blocker(target, _moved_upstream(t, target)):
        return False
    if t.facts.load1 > policy.load_pause_threshold:
        return False
    if len(t.leases) >= policy.max_workers:
        return False
    if sum(1 for s in t.leases if repo_of(s) == repo) >= policy.max_workers_per_repo:
        return False
    rec = t.record_of(subject)
    available = set(t.facts.available_engines)
    engine: EnumLandingEngine | None = next(
        (
            allowed
            for e in policy.engine_ladder[rec.ladder_index :]
            if (allowed := _allowed_worker_engine(e, available)) is not None
        ),
        None,
    )
    if engine is None:
        return False
    deadline = t.now + timedelta(seconds=policy.lease_seconds)
    lease_id = t.bridge.acquire(subject, t.now, deadline)
    t.leases[subject] = ModelLandingLease(
        pr=subject,
        lease_id=lease_id,
        brief_class=brief_class,
        engine=engine,
        dispatched_at=t.now,
        deadline_at=deadline,
        dispatch_head=head,
        seen_heads=(head,),
        last_seen_head=head,
        dispatch_red_checks=tuple(sorted(red_checks)),
    )
    if target is not None and _upstream_hold_stands(t, target):
        t.put_record(subject, awaiting_head=None)
    else:
        t.put_record(subject, awaiting_head=None, upstream_hold=None)
    t.emit(
        ModelLandingAction(
            kind=EnumLandingActionKind.DISPATCH_WORKER,
            subject=subject,
            head_sha=head,
            lease_id=lease_id,
            brief=ModelLandingWorkerBrief(
                brief_class=brief_class,
                pr=subject,
                head_sha=head,
                lease_id=lease_id,
                engine=engine,
                deadline_at=deadline,
                instructions=BRIEF_INSTRUCTIONS[brief_class],
            ),
        )
    )
    return True


# ---------------------------------------------------------------- companions
def _classify(
    t: _Tick, member: ModelLandingMemberRef
) -> tuple[EnumLandingMemberPosition, EnumLandingMemberEligibility] | None:
    facts = t.prs.get(member.pr)
    if facts is None:
        return None  # unknown: fail closed
    if facts.state is not EnumLandingPrState.OPEN:
        return EnumLandingMemberPosition.GONE, EnumLandingMemberEligibility.EXCLUDED
    position = (
        EnumLandingMemberPosition.CURRENT
        if facts.head_sha == member.head_sha
        else EnumLandingMemberPosition.MOVED
    )
    if facts.collaborator:
        return position, EnumLandingMemberEligibility.EXCLUDED
    if facts.suspensions:
        return position, EnumLandingMemberEligibility.SUSPENDED
    return position, EnumLandingMemberEligibility.ELIGIBLE


def _verdict(
    t: _Tick, comp: ModelLandingCompanionFacts, verdict: EnumLandingCompanionVerdict
) -> None:
    t.verdicts.append(
        ModelLandingCompanionVerdictRow(companion=comp.pr, verdict=verdict)
    )


def _close(t: _Tick, comp: ModelLandingCompanionFacts, replacement: str | None) -> None:
    t.closing.add(comp.pr)
    if comp.pr in t.close_requested:
        # closed last tick and still open: a worker closes it (companion_orphan)
        _try_dispatch(
            t, comp.pr, EnumLandingBriefClass.COMPANION_ORPHAN, comp.head_sha, ()
        )
        t.close_next.add(comp.pr)
        return
    t.emit(
        ModelLandingAction(
            kind=EnumLandingActionKind.COMPANION_CLOSE,
            subject=comp.pr,
            replacement=replacement,
        )
    )
    t.close_next.add(comp.pr)


def _request(
    t: _Tick,
    target_repo: str,
    members: tuple[ModelLandingMemberRef, ...],
    old: str | None,
) -> None:
    key = rebuild_key(target_repo, members)
    rec = ModelLandingRebuildRecord(
        key=key,
        target_repo=target_repo,
        members=members,
        old_companion=old,
        status=EnumLandingRebuildStatus.PENDING,
        attempts=1,
        producer_release=t.facts.producer_release,
    )
    t.rebuilds[key] = rec
    _deliver(t, rec)


def _companion(t: _Tick, comp: ModelLandingCompanionFacts) -> None:
    """R2: rules 1 to 5, after supersession and pending requests."""
    V = EnumLandingCompanionVerdict  # noqa: N806 - short alias for the verdicts
    classes = [(m, _classify(t, m)) for m in sorted(comp.members, key=lambda m: m.pr)]
    known = [(m, c) for m, c in classes if c is not None]
    if len(known) != len(classes):
        _verdict(t, comp, V.WAIT)
        return
    own = sorted(
        (r for r in t.rebuilds.values() if r.old_companion == comp.pr),
        key=lambda r: r.key,
    )
    pending = any(r.status is EnumLandingRebuildStatus.PENDING for r in own)
    done = [r for r in own if r.status is EnumLandingRebuildStatus.SUCCEEDED]
    if done and not pending:
        _verdict(t, comp, V.SUPERSEDED)
        _close(t, comp, done[0].replacement)
        return
    eligible = [m for m, c in known if c[1] is EnumLandingMemberEligibility.ELIGIBLE]
    suspended = [m for m, c in known if c[1] is EnumLandingMemberEligibility.SUSPENDED]
    ready = all(
        c == (EnumLandingMemberPosition.CURRENT, EnumLandingMemberEligibility.ELIGIBLE)
        for _, c in known
    )
    if not eligible:
        if pending:
            _verdict(t, comp, V.PENDING_REBUILD)
        elif suspended:
            _verdict(t, comp, V.WAIT)
        else:
            _verdict(t, comp, V.CLOSE)
            _close(t, comp, None)
        return
    if not ready:
        members = tuple(
            ModelLandingMemberRef(pr=m.pr, head_sha=t.prs[m.pr].head_sha)
            for m in eligible
        )
        key = rebuild_key(repo_of(comp.pr), members)
        if key in t.rebuilds:
            status = t.rebuilds[key].status
            _verdict(
                t,
                comp,
                V.PENDING_REBUILD
                if status is EnumLandingRebuildStatus.PENDING
                else V.REBUILD_ALREADY_REQUESTED,
            )
        elif any(m.pr in t.leases for m in members):
            _verdict(t, comp, V.REBUILD_HELD_BY_LEASE)
        else:
            _request(t, repo_of(comp.pr), members, comp.pr)
            for m in suspended:
                t.uncovered.setdefault(
                    m.pr, ModelLandingUncovered(pr=m.pr, target_repo=repo_of(comp.pr))
                )
            _verdict(t, comp, V.REBUILD)
        return
    if pending:
        _verdict(t, comp, V.PENDING_REBUILD)
    elif comp.ci is EnumLandingCi.GREEN:
        _verdict(t, comp, V.MERGE)
        t.emit(
            ModelLandingAction(
                kind=EnumLandingActionKind.MERGE,
                subject=comp.pr,
                head_sha=comp.head_sha,
            )
        )
        t.elig_reruns.extend(
            ModelLandingEligibilityRerun(pr=m.pr, companion=comp.pr) for m, _ in known
        )
    elif comp.ci is EnumLandingCi.RED:
        _verdict(t, comp, V.COMPANION_RED)
        _try_dispatch(
            t, comp.pr, EnumLandingBriefClass.COMPANION_RED, comp.head_sha, ()
        )
    else:
        _verdict(t, comp, V.CI_PENDING)


def _cover(t: _Tick) -> None:
    """An uncovered member that is eligible again gets its own request (LCover)."""
    for pr in sorted(t.uncovered):
        unc = t.uncovered[pr]
        facts = t.prs.get(pr)
        if facts is None or facts.state is not EnumLandingPrState.OPEN:
            del t.uncovered[pr]
            continue
        if facts.suspensions or facts.collaborator or pr in t.leases:
            continue
        del t.uncovered[pr]
        members = (ModelLandingMemberRef(pr=pr, head_sha=facts.head_sha),)
        carried = any(
            c.state is EnumLandingPrState.OPEN
            and c.pr not in t.closing
            and any(m.pr == pr and m.head_sha == facts.head_sha for m in c.members)
            for c in t.comps.values()
        )
        if carried or rebuild_key(unc.target_repo, members) in t.rebuilds:
            continue
        _request(t, unc.target_repo, members, None)


# ------------------------------------------------------------------- causes
_CAUSE_HISTORY_LIMIT = 8


def _spent(
    rec: ModelLandingCauseRecord,
    lease: ModelLandingLease,
    outcome: EnumLandingOutcome,
    reason: EnumLandingOutcomeReason,
    result: ModelLandingWorkerResult | None = None,
) -> tuple[ModelLandingCauseAttempt, ...]:
    """The cause's history with this attempt appended, bounded to the newest."""
    entry = ModelLandingCauseAttempt(
        engine=lease.engine,
        outcome=outcome,
        reason=reason,
        blocker_kind=result.blocker_kind if result is not None else None,
        blocker_ref=result.blocker_ref if result is not None else None,
    )
    return (*rec.history, entry)[-_CAUSE_HISTORY_LIMIT:]


def _cause_lease_ended(t: _Tick, lease: ModelLandingLease) -> None:
    """A cause lease confirmed terminated with no result.

    The deadline passing with the process alive spends an attempt, and so does
    an exit with no result at or after the spawn window (LC-F2: counted
    nowhere, a cause whose worker keeps dying was redispatched without bound).
    Only an exit inside the window (a usage limit, a spawn failure) counts
    toward the spawn-failure budget instead; a revoke spends nothing.
    """
    if lease.result_recorded_at is not None:
        return
    policy = t.facts.policy
    if lease.revoked:
        why = EnumLandingOutcomeReason.REVOKED
    elif t.now >= lease.deadline_at:
        why = EnumLandingOutcomeReason.DEADLINE
    else:
        why = EnumLandingOutcomeReason.EXITED
    t.recorded.append(
        ModelLandingRecordedOutcome(
            pr=lease.pr,
            lease_id=lease.lease_id,
            outcome=EnumLandingOutcome.TIMED_OUT,
            reason=why,
        )
    )
    rec = t.causes.get(lease.pr)
    if rec is None:
        return
    update: dict[str, object] = {"outcome": EnumLandingOutcome.TIMED_OUT, "reason": why}
    window = timedelta(seconds=policy.cause_spawn_failure_seconds)
    if why is EnumLandingOutcomeReason.EXITED and t.now - lease.dispatched_at < window:
        update["spawn_failures"] = rec.spawn_failures + 1
        update["history"] = _spent(rec, lease, EnumLandingOutcome.TIMED_OUT, why)
    elif why is not EnumLandingOutcomeReason.REVOKED:
        update["attempts"] = rec.attempts + 1
        update["history"] = _spent(rec, lease, EnumLandingOutcome.TIMED_OUT, why)
    t.causes[lease.pr] = rec.model_copy(update=update)


def _read_cause_result(
    t: _Tick, lease: ModelLandingLease, result: ModelLandingWorkerResult
) -> None:
    """A cause worker's one result: recorded, verified, and one attempt spent."""
    key = lease.pr
    kind = result.kind
    outcome = EnumLandingOutcome.INVALID
    reason = EnumLandingOutcomeReason.NONE
    if kind is EnumLandingResultKind.CAUSE_FIX_SUBMITTED:
        fix = t.prs.get(result.fix_ref) if result.fix_ref else None
        verified = (
            fix is not None
            and result.fix_head is not None
            and (
                fix.state is EnumLandingPrState.MERGED
                or (
                    fix.state is EnumLandingPrState.OPEN
                    and fix.head_sha == result.fix_head
                )
            )
        )
        if verified:
            outcome = EnumLandingOutcome.CAUSE_FIX_SUBMITTED
        else:
            reason = EnumLandingOutcomeReason.UNVERIFIED_CLAIM
    elif kind is EnumLandingResultKind.CAUSE_NOT_SHARED:
        outcome = EnumLandingOutcome.CAUSE_NOT_SHARED
    elif kind is EnumLandingResultKind.EXTERNAL_BLOCKER:
        if result.blocker_kind is not None and result.blocker_ref:
            outcome = EnumLandingOutcome.EXTERNAL_BLOCKER
        else:
            reason = EnumLandingOutcomeReason.BARE_BLOCKED
    elif kind in _INVALID_REASON:
        reason = _INVALID_REASON[kind]
    else:  # a per-PR result from a cause worker
        reason = EnumLandingOutcomeReason.UNVERIFIED_CLAIM
    t.recorded.append(
        ModelLandingRecordedOutcome(
            pr=key, lease_id=lease.lease_id, outcome=outcome, reason=reason
        )
    )
    if outcome is EnumLandingOutcome.INVALID:
        t.violations.append(
            ModelLandingViolation(pr=key, lease_id=lease.lease_id, reason=reason)
        )
    rec = t.causes.get(key)
    if rec is None:
        return
    update: dict[str, object] = {
        "attempts": rec.attempts + 1,
        "outcome": outcome,
        "reason": reason,
        "history": _spent(rec, lease, outcome, reason, result),
    }
    if (
        outcome is EnumLandingOutcome.EXTERNAL_BLOCKER
        and result.blocker_kind in OPERATOR_NEED_BLOCKERS
    ):
        update["operator_need"] = result.blocker_kind
    if outcome is EnumLandingOutcome.CAUSE_FIX_SUBMITTED:
        update.update(fix_ref=result.fix_ref, fix_head=result.fix_head, rerun_at=None)
    elif outcome is EnumLandingOutcome.CAUSE_NOT_SHARED:
        # back to the per-PR path at rung 0; the key stays blocked on this base
        update["not_shared_base_head"] = _base_head(t, rec.repo)
        current = tuple(
            ModelLandingMemberRef(pr=m.pr, head_sha=t.prs[m.pr].head_sha)
            for m in rec.members
            if m.pr in t.prs
        )
        if current:
            update["members"] = current
        for m in current:
            t.put_record(
                m.pr,
                ladder_index=0,
                parked_head=None,
                parked_fingerprint="",
                exhaustion_owner=None,
                awaiting_head=None,
            )
    t.causes[key] = rec.model_copy(update=update)


def _parked(t: _Tick, rec: ModelLandingCauseRecord) -> bool:
    """Parked until ``_advance_causes`` ends it; the clock alone does not."""
    return rec.parked_until is not None


def _leased_or_fixing(t: _Tick, rec: ModelLandingCauseRecord) -> bool:
    leased = (
        rec.key in t.leases and rec.outcome is not EnumLandingOutcome.CAUSE_NOT_SHARED
    )
    fixing = rec.outcome is EnumLandingOutcome.CAUSE_FIX_SUBMITTED
    return leased or fixing


def _active(t: _Tick, rec: ModelLandingCauseRecord) -> bool:
    """A live cause: a live lease, a fix PR in flight, or a park."""
    return _leased_or_fixing(t, rec) or _parked(t, rec)


def _holds_members(t: _Tick, rec: ModelLandingCauseRecord) -> bool:
    """A cause holding its members off per-PR dispatch.

    A live lease, a fix PR in flight, or a park that an owner's CLAIM still
    covers. A park alone does not: its members take the per-PR path.
    """
    return _leased_or_fixing(t, rec) or (_parked(t, rec) and _owned(t, rec))


def _blocks(t: _Tick, rec: ModelLandingCauseRecord) -> bool:
    """cause_not_shared blocks its key while the base head it was given on stands.

    A verdict given with no base head read, or read again with none, holds only
    while every member is open at the head it was given on.
    """
    if rec.outcome is not EnumLandingOutcome.CAUSE_NOT_SHARED:
        return False
    now = _base_head(t, rec.repo)
    if rec.not_shared_base_head is not None and now is not None:
        return now == rec.not_shared_base_head
    for m in rec.members:
        p = t.prs.get(m.pr)
        if p is None or p.state is not EnumLandingPrState.OPEN:
            return False
        if p.head_sha != m.head_sha:
            return False
    return True


def _bus_owned(t: _Tick, subject: str) -> bool:
    """Owned by the red-CI bus path: a member PR it claimed, or the cause its owner key names."""
    return any(
        subject in (f"{o.repo}#{o.pr_number}", o.owner_key) for o in t.facts.bus_owners
    )


def _owned(t: _Tick, rec: ModelLandingCauseRecord) -> bool:
    """Owned by a live CLAIM naming the cause (by key, or by its repo and a check)."""
    checks = {pair.check for pair in rec.pairs}
    return any(
        owner.cause == rec.key
        or (owner.cause is None and owner.repo == rec.repo and owner.check in checks)
        for owner in t.facts.cause_owners
    )


def _cause_exhaustion_owner(
    t: _Tick, rec: ModelLandingCauseRecord
) -> ModelLandingExhaustionOwner:
    """A live claimant takes precedence over the persisted accountable owner.

    Resolve competing observations by exact cause before check, then lane,
    independent of snapshot order. Accountability alone is never a live claim.
    """
    checks = {pair.check for pair in rec.pairs}
    owners = sorted(
        (
            owner
            for owner in t.facts.cause_owners
            if owner.cause == rec.key
            or (
                owner.cause is None and owner.repo == rec.repo and owner.check in checks
            )
        ),
        key=lambda owner: (owner.cause != rec.key, owner.lane),
    )
    if owners:
        return ModelLandingExhaustionOwner(
            kind="lane", name=owners[0].lane, source="claim"
        )
    return _accountable_owner(t, rec.exhaustion_owner)


def _keep_cause(t: _Tick, rec: ModelLandingCauseRecord) -> bool:
    return (
        rec.key in t.formed or rec.key in t.leases or _active(t, rec) or _blocks(t, rec)
    )


def _regraded(t: _Tick, rec: ModelLandingCauseRecord) -> bool:
    """Every member rerun after the fix merged has graded again (or moved on)."""
    assert rec.rerun_at is not None
    for m in rec.members:
        p = t.prs.get(m.pr)
        if p is None or p.state is not EnumLandingPrState.OPEN:
            continue
        if ModelLandingMemberRef(pr=m.pr, head_sha=p.head_sha) not in rec.rerun_heads:
            continue  # its head moved: its own change, graded with the clusters
        if p.ci is EnumLandingCi.PENDING:
            return False
        if not any(
            run.head_sha == p.head_sha and run.created_at >= rec.rerun_at
            for run in p.rerun_runs
        ):
            return False
    return True


def _base_head(t: _Tick, repo: str) -> str | None:
    """The repo's base head as read this tick; None when the snapshot lacks it."""
    return next((h.head_sha for h in t.facts.base_heads if h.repo == repo), None)


def _base_moved(t: _Tick, rec: ModelLandingCauseRecord) -> bool:
    """The base head read now differs from the one the cause parked on."""
    now = _base_head(t, rec.repo)
    return (
        rec.parked_base_head is not None
        and now is not None
        and now != rec.parked_base_head
    )


def _advance_causes(t: _Tick) -> None:
    """Parks end; a merged fix reruns each member head once; a re-grade ends the attempt.

    A RELEASE row after the park began starts a fresh episode. A park left by
    the default ladder also ends when the base head moves, into one more
    diagnosis attempt, and with no base head read at the park, at its window. A
    park on an operator need ends on the RELEASE row alone.
    """
    policy = t.facts.policy
    park = timedelta(hours=policy.cause_park_hours)
    fresh: dict[str, object] = {
        "parked_until": None,
        "exhaustion_owner": None,
        "parked_base_head": None,
        "not_shared_base_head": None,
        "attempts": 0,
        "spawn_failures": 0,
        "outcome": None,
        "reason": EnumLandingOutcomeReason.NONE,
        "operator_need": None,
        "history": (),
    }
    for key in sorted(t.causes):
        rec = t.causes[key]
        if rec.parked_until is not None:
            start = rec.parked_until - park
            released = any(
                r.cause == key and r.at >= start for r in t.facts.cause_releases
            )
            lapsed = (
                rec.parked_base_head is None
                and rec.operator_need is None
                and t.now >= rec.parked_until
            )
            if released or lapsed:
                rec = rec.model_copy(update={**fresh, "ticketed": None})
            elif rec.operator_need is None and _base_moved(t, rec):
                rec = rec.model_copy(
                    update={
                        **fresh,
                        "attempts": min(rec.attempts, policy.cause_attempt_budget),
                        "history": rec.history,
                    }
                )
            else:
                owner = _cause_exhaustion_owner(t, rec)
                rec = rec.model_copy(update={"exhaustion_owner": owner})
                t.degraded.append(
                    ModelLandingDegraded(
                        reason=EnumLandingDegradedReason.CAUSE_EXHAUSTED,
                        subject=key,
                        owner=owner,
                    )
                )
        if rec.outcome is EnumLandingOutcome.CAUSE_FIX_SUBMITTED and rec.fix_ref:
            fix = t.prs.get(rec.fix_ref)
            ended = False
            if fix is None or fix.state is EnumLandingPrState.OPEN:
                pass  # members wait on the fix PR (an unread fix PR fails closed)
            elif fix.state is EnumLandingPrState.CLOSED:
                ended = True  # closed unmerged: the attempt failed
            elif rec.rerun_at is None:
                heads: list[ModelLandingMemberRef] = []
                for m in sorted(rec.members, key=lambda m: m.pr):
                    p = t.prs.get(m.pr)
                    if (
                        p is None
                        or p.state is not EnumLandingPrState.OPEN
                        or p.collaborator
                    ):
                        continue
                    ref = ModelLandingMemberRef(pr=m.pr, head_sha=p.head_sha)
                    if ref in rec.rerun_heads:
                        continue
                    heads.append(ref)
                    t.emit(
                        ModelLandingAction(
                            kind=EnumLandingActionKind.RERUN,
                            subject=m.pr,
                            head_sha=p.head_sha,
                        )
                    )
                rec = rec.model_copy(
                    update={
                        "rerun_at": t.now,
                        "rerun_heads": (*rec.rerun_heads, *heads),
                    }
                )
            else:
                ended = _regraded(t, rec)
            if ended:
                rec = rec.model_copy(
                    update={
                        "outcome": None,
                        "reason": EnumLandingOutcomeReason.NONE,
                        "rerun_at": None,
                    }
                )
        t.causes[key] = rec


def _excluded_from_cause(t: _Tick, p: ModelLandingPrFacts) -> bool:
    """Exclude foreign changes and established upstream dependencies.

    A blocker reference alone can be a companion wait on an individual PR.
    It does not establish that the shared repair depends on that companion.
    """
    return (
        p.collaborator
        or bool(p.open_parents)
        or _external_judgement_stands(t, p)
        or _cross_repo_owner(t, p) is not None
    )


def _cause_candidate(t: _Tick, p: ModelLandingPrFacts) -> bool:
    """A red PR that may join a cluster.

    A person's hold, a draft and do-not-land never join; a lane's CLAIM
    (``owned``) does; a ``gate`` joins once it is older than the stall window.
    A head whose one rerun is still unused reruns first.
    """
    if (
        p.state is not EnumLandingPrState.OPEN
        or p.ci is not EnumLandingCi.RED
        or _excluded_from_cause(t, p)
    ):
        return False
    if any(s in CAUSE_EXCLUDED_SUSPENSIONS for s in p.suspensions):
        return False
    if EnumLandingSuspension.GATE in p.suspensions:
        stall = timedelta(minutes=t.facts.policy.wait_stall_minutes)
        if p.gate_since is None or t.now - p.gate_since <= stall:
            return False
    if _running_under_ended_lease(t, p) or _shared_verdict_refs(
        t, p, t.record_of(p.pr)
    ):
        return False
    return not (
        p.red_class in RERUNNABLE_RED_CLASSES
        and p.head_sha not in t.record_of(p.pr).rerun_heads
    )


def _pairs_of(t: _Tick, p: ModelLandingPrFacts) -> list[tuple[str, str, str]]:
    """The (check, signature, annotation) of each readable, clusterable red check."""
    excluded = set(t.facts.policy.cluster_excluded_checks)
    out = []
    for check in sorted(set(p.red_checks)):
        if check in excluded:
            continue
        text = p.red_annotations.get(check)
        signature = normalize_signature(check, text)
        if signature != UNREAD and text is not None:
            out.append((check, signature, text))
    return out


@dataclass
class _Cause:
    key: str
    repo: str
    pairs: list[ModelLandingCausePair]
    members: set[str]


def _parked_pr(t: _Tick, p: ModelLandingPrFacts) -> bool:
    rec = t.record_of(p.pr)
    return (
        rec.parked_head is not None
        and rec.parked_head == p.head_sha
        and rec.parked_fingerprint == t.fingerprint(p.pr)
        and not _blocked_reds_changed(rec, p)
    )


def _form_causes(t: _Tick) -> None:
    """Clusters, largest first with absorption, then escalated singletons; upserted by key."""
    policy = t.facts.policy
    floor = set(t.facts.floor_breached_repos)
    held_members = {
        m.pr for rec in t.causes.values() if _active(t, rec) for m in rec.members
    }
    # A confirmed block must not immediately dispatch the same work as a
    # shared cause or as a parked singleton with a readable annotation.
    held_members.update(
        pr
        for pr, rec in t.records.items()
        if rec.blocked_reason not in ("", EnumLandingOutcomeReason.BARE_BLOCKED)
        and pr in t.prs
        and _parked_pr(t, t.prs[pr])
    )
    groups: dict[tuple[str, str, str], set[str]] = {}
    examples: dict[tuple[str, str, str], str] = {}
    for p in sorted(t.prs.values(), key=lambda p: p.pr):
        if p.pr in held_members or not _cause_candidate(t, p):
            continue
        for check, signature, text in _pairs_of(t, p):
            group = (repo_of(p.pr), check, signature)
            groups.setdefault(group, set()).add(p.pr)
            examples.setdefault(group, text)

    def need(repo: str) -> int:
        if repo in floor:
            return policy.cluster_min_members_floor
        return policy.cluster_min_members

    clusters = sorted(
        ((g, frozenset(m)) for g, m in groups.items() if len(m) >= need(g[0])),
        key=lambda c: (-len(c[1]), c[0]),
    )
    chosen: list[_Cause] = []
    taken: dict[str, str] = {}
    for (repo, check, signature), members in clusters:
        pair = ModelLandingCausePair(
            check=check,
            signature=signature,
            example=examples[(repo, check, signature)],
            members=len(members),
        )
        host = next(
            (
                c
                for c in chosen
                if c.repo == repo
                and len(members & c.members)
                >= policy.cluster_absorb_ratio * len(members)
            ),
            None,
        )
        if host is not None:
            host.pairs.append(pair)
            for pr in sorted(members - taken.keys()):
                host.members.add(pr)
                taken[pr] = host.key
            continue
        free = set(members - taken.keys())
        if len(free) < need(repo):
            continue
        cause = _Cause(cause_key(repo, signature), repo, [pair], free)
        chosen.append(cause)
        taken.update(dict.fromkeys(free, cause.key))
    for p in sorted(t.prs.values(), key=lambda p: p.pr):
        if (
            p.pr in taken
            or p.pr in held_members
            or p.state is not EnumLandingPrState.OPEN
            or _excluded_from_cause(t, p)
            or any(s in CAUSE_EXCLUDED_SUSPENSIONS for s in p.suspensions)
            or _running_under_ended_lease(t, p)
            or not _parked_pr(t, p)
        ):
            continue
        pairs = [
            ModelLandingCausePair(check=c, signature=s, example=x, members=1)
            for c, s, x in _pairs_of(t, p)
        ]
        if not pairs:
            continue  # unread: no signature to key a cause by; it stays parked
        cause = _Cause(
            cause_key(repo_of(p.pr), pairs[0].signature), repo_of(p.pr), pairs, {p.pr}
        )
        if any(c.key == cause.key for c in chosen):
            continue
        chosen.append(cause)
        taken[p.pr] = cause.key
    for cause in chosen:
        _upsert_cause(t, cause)


def _upsert_cause(t: _Tick, cause: _Cause) -> None:
    members = tuple(
        ModelLandingMemberRef(pr=pr, head_sha=t.prs[pr].head_sha)
        for pr in sorted(cause.members)
    )
    rec = t.causes.get(cause.key)
    if rec is not None and rec.outcome is EnumLandingOutcome.CAUSE_NOT_SHARED:
        if _blocks(t, rec):
            return  # not shared on this base: no cause, members stay per-PR
        rec = None  # the base moved (or a member, with no base read): a fresh cause
    if rec is None:
        rec = ModelLandingCauseRecord(
            key=cause.key, repo=cause.repo, pairs=tuple(cause.pairs), members=members
        )
    elif _active(t, rec):  # new PRs failing an active cause join it
        known = {(p.check, p.signature) for p in rec.pairs}
        pairs = (
            *rec.pairs,
            *(p for p in cause.pairs if (p.check, p.signature) not in known),
        )
        joined = {m.pr: m for m in rec.members}
        for m in members:
            joined.setdefault(m.pr, m)
        rec = rec.model_copy(
            update={
                "pairs": pairs,
                "members": tuple(joined[pr] for pr in sorted(joined)),
            }
        )
    else:
        rec = rec.model_copy(update={"pairs": tuple(cause.pairs), "members": members})
    t.causes[cause.key] = rec
    t.formed.add(cause.key)


def _covering_escalation(
    t: _Tick, rec: ModelLandingCauseRecord
) -> ModelLandingCauseEscalation | None:
    """The ledger MSG that already escalates this cause's open park episode (LC-F3).

    A row covers the episode when it is younger than a park and no RELEASE row
    naming the cause is dated at or after it. The newest such row wins, ties by
    key, so the choice does not depend on input order.
    """
    park = timedelta(hours=t.facts.policy.cause_park_hours)
    rows = [
        r
        for r in t.facts.cause_escalations
        if r.cause == rec.key
        and t.now < r.at + park
        and not any(
            rel.cause == rec.key and rel.at >= r.at for rel in t.facts.cause_releases
        )
    ]
    return max(rows, key=lambda r: (r.at, r.dedupe_key), default=None)


def _park(t: _Tick, rec: ModelLandingCauseRecord) -> None:
    """A spent cause parks. A blocker only the operator can clear asks once; the rest file a ticket.

    The operator question is deduped on the ledger row. When the ledger already
    holds this episode's operator MSG (the controller died between the append
    and the state write), the park adopts that row's time and key and emits
    nothing: the state file only caches the answer. Any other spent cause files
    one ticket carrying its attempts, once for as long as the cause lives, and
    asks nobody.
    """
    park = timedelta(hours=t.facts.policy.cause_park_hours)
    ask = rec.operator_need is not None
    row = _covering_escalation(t, rec) if ask else None
    if row is not None:
        until = row.at + park
        dedupe = row.dedupe_key
    else:
        until = t.now + park
        dedupe = f"{rec.key}@{until.isoformat()}"
    update: dict[str, object] = {
        "parked_until": until,
        "parked_base_head": _base_head(t, rec.repo),
        "exhaustion_owner": _cause_exhaustion_owner(t, rec),
    }
    if ask:
        update["escalated"] = dedupe
    file_ticket = not ask and rec.ticketed is None
    if file_ticket:
        update["ticketed"] = dedupe
    t.causes[rec.key] = rec.model_copy(update=update)
    t.degraded.append(
        ModelLandingDegraded(
            reason=EnumLandingDegradedReason.CAUSE_EXHAUSTED,
            subject=rec.key,
            owner=t.causes[rec.key].exhaustion_owner,
        )
    )
    if ask and row is None and rec.escalated != dedupe:
        t.emit(
            ModelLandingAction(
                kind=EnumLandingActionKind.ESCALATE_OPERATOR,
                subject=rec.key,
                owner=t.causes[rec.key].exhaustion_owner,
                members=rec.members,
                dedupe_key=dedupe,
            )
        )
    if file_ticket:
        t.emit(
            ModelLandingAction(
                kind=EnumLandingActionKind.FILE_CAUSE_TICKET,
                subject=rec.key,
                owner=t.causes[rec.key].exhaustion_owner,
                members=rec.members,
                dedupe_key=dedupe,
                attempts=rec.history,
            )
        )


def _try_dispatch_cause(t: _Tick, rec: ModelLandingCauseRecord) -> bool:
    """One lease per cause key, under the cause caps and inside the pool (D5)."""
    policy = t.facts.policy
    key = rec.key
    if key in t.leases or _parked(t, rec) or _active(t, rec) or _owned(t, rec):
        return False
    if _bus_owned(t, key):
        return False
    if rec.repo in t.draining or t.held(rec.repo):
        return False
    diagnosis = rec.attempts == policy.cause_attempt_budget
    if (
        rec.operator_need is not None
        or rec.attempts > policy.cause_attempt_budget
        or rec.spawn_failures >= policy.cause_spawn_failure_budget
    ):
        _park(t, rec)
        return False
    if t.facts.load1 > policy.load_pause_threshold:
        return False
    if len(t.leases) >= policy.max_workers:
        return False
    cause_leases = [s for s in t.leases if is_cause(s)]
    if len(cause_leases) >= policy.max_cause_workers:
        return False
    if sum(1 for s in cause_leases if repo_of(s) == rec.repo) >= (
        policy.max_cause_workers_per_repo
    ):
        return False
    if (
        sum(1 for s in t.leases if repo_of(s) == rec.repo)
        >= policy.max_workers_per_repo
    ):
        return False
    ladder = policy.cause_engine_ladder
    available = set(t.facts.available_engines)
    if diagnosis:  # the budget is spent: one attempt by the strongest engine
        engine = _allowed_worker_engine(policy.cause_diagnosis_engine, available)
    else:
        engine = next(
            (
                allowed
                for e in ladder[min(rec.attempts, len(ladder) - 1) :]
                if (allowed := _allowed_worker_engine(e, available)) is not None
            ),
            None,
        )
    if engine is None:
        return False
    brief_class = (
        EnumLandingBriefClass.CAUSE_DIAGNOSIS
        if diagnosis
        else EnumLandingBriefClass.SHARED_CAUSE
    )
    deadline = t.now + timedelta(seconds=policy.cause_lease_seconds)
    lease_id = t.bridge.acquire(key, t.now, deadline)
    head = rec.members[0].head_sha
    checks = tuple(sorted({pair.check for pair in rec.pairs}))
    t.leases[key] = ModelLandingLease(
        pr=key,
        lease_id=lease_id,
        brief_class=EnumLandingBriefClass.SHARED_CAUSE,
        engine=engine,
        dispatched_at=t.now,
        deadline_at=deadline,
        dispatch_head=head,
        seen_heads=(head,),
        last_seen_head=head,
        dispatch_red_checks=checks,
    )
    t.causes[key] = rec.model_copy(
        update={"outcome": None, "reason": EnumLandingOutcomeReason.NONE}
    )
    base = {
        check
        for repo_checks in t.facts.base_red_checks
        if repo_checks.repo == rec.repo
        for check in repo_checks.checks
    }
    t.emit(
        ModelLandingAction(
            kind=EnumLandingActionKind.DISPATCH_WORKER,
            subject=key,
            head_sha=head,
            lease_id=lease_id,
            members=rec.members,
            cause_brief=ModelLandingCauseBrief(
                brief_class=brief_class,
                prior_attempts=rec.history if diagnosis else (),
                cause=key,
                repo=rec.repo,
                pairs=rec.pairs,
                members=rec.members,
                base_failing_checks=tuple(c for c in checks if c in base),
                attempt=rec.attempts + 1,
                lease_id=lease_id,
                engine=engine,
                deadline_at=deadline,
                instructions=BRIEF_INSTRUCTIONS[brief_class],
            ),
        )
    )
    return True


def _dispatch_causes(t: _Tick) -> None:
    """Causes go before per-PR workers: floor-breached repos first, then size, then key."""
    floor = set(t.facts.floor_breached_repos)
    order = sorted(
        (t.causes[k] for k in t.formed),
        key=lambda r: (r.repo not in floor, -len(r.members), r.key),
    )
    for rec in order:
        _try_dispatch_cause(t, t.causes[rec.key])
    for rec in t.causes.values():
        if _holds_members(t, rec) or (rec.key in t.formed and _owned(t, rec)):
            t.suppressed.update(m.pr for m in rec.members)


# ----------------------------------------------------------------------- PRs
def _mergeable(p: ModelLandingPrFacts) -> bool:
    """Green and clean; on a merge-queue base a behind head counts as clean (OMN-19998)."""
    if p.ci is not EnumLandingCi.GREEN:
        return False
    if p.merge_state is EnumLandingMergeState.CLEAN:
        return True
    return p.merge_queue and p.merge_state is EnumLandingMergeState.BEHIND


def _dispatch_proof(t: _Tick, p: ModelLandingPrFacts) -> None:
    """Dispatch one proof worker for a head no Lab line names, once per head (OMN-26736)."""
    rec = t.record_of(p.pr)
    if p.head_sha in rec.proof_heads:
        return
    if _try_dispatch(t, p.pr, EnumLandingBriefClass.PROOF, p.head_sha, ()):
        t.put_record(p.pr, proof_heads=(*rec.proof_heads, p.head_sha))


def _dispatch_merged_tree(t: _Tick, p: ModelLandingPrFacts, base_head: str) -> None:
    """Dispatch one merged-tree worker per head and base head (OMN-21877); the key rides the proof heads."""
    rec = t.record_of(p.pr)
    key = f"merged-tree:{p.head_sha}:{base_head}"
    if key in rec.proof_heads:
        return
    if _try_dispatch(t, p.pr, EnumLandingBriefClass.MERGED_TREE, p.head_sha, ()):
        t.put_record(p.pr, proof_heads=(*rec.proof_heads, key))


def _merge(t: _Tick, p: ModelLandingPrFacts) -> None:
    """Merge pinned to the head; a runtime PR lands only holding the token (R6).

    A head on which a recorded verdict refuses a binding is not merged until a newer verdict accepts that
    binding or the head changes (OMN-20497).

    A PR that carries a lab-bound check lands only on a pass of the current attempt on this exact head (J8): any
    other reading holds the head with its own named reason. A new-work PR lands only on a CLEAN review verdict for
    its exact head: any other review reading holds the head with its own named reason. A new-work PR also lands
    only with a success ``fable-review-gate`` commit status on its exact head: a missing, failing, unread or
    older-head status holds it with its own named reason.
    """
    if refused_bindings(p.binding_verdicts, p.head_sha):
        t.skips[p.pr] = EnumLandingLandSkipReason.BINDING_REFUSED
        return
    reading = read_lab_check(p, t.now, t.facts.policy)
    if reading is not None and reading.verdict is not EnumLabCheckVerdict.PASS:
        t.skips[p.pr] = SKIP_FOR_VERDICT[reading.verdict]
        return
    lab_line = read_lab_line_gate(p, t.facts.policy)
    if lab_line is not None and lab_line.verdict is not EnumLabLineVerdict.PASS:
        t.skips[p.pr] = EnumLandingLandSkipReason.LAB_LINE_NEEDS_PROOF
        _dispatch_proof(t, p)
        return
    review = read_review_gate(p, t.facts.policy)
    if review is not None and review.verdict is not EnumReviewGateVerdict.PASS:
        t.skips[p.pr] = SKIP_FOR_REVIEW[review.verdict]
        return
    status = read_review_status_gate(p, t.facts.policy)
    if status is not None and status.verdict is not EnumReviewStatusVerdict.PASS:
        t.skips[p.pr] = SKIP_FOR_REVIEW_STATUS[status.verdict]
        return
    downstream = read_downstream_gate(p, t.facts.policy)
    if (
        downstream is not None
        and downstream.verdict is not EnumDownstreamGateVerdict.PASS
    ):
        t.skips[p.pr] = SKIP_FOR_DOWNSTREAM[downstream.verdict]
        return
    merged_tree = read_merged_tree_gate(p, t.facts.policy)
    if (
        merged_tree is not None
        and merged_tree.verdict is not EnumMergedTreeVerdict.PASS
    ):
        t.skips[p.pr] = SKIP_FOR_MERGED_TREE[merged_tree.verdict]
        if (
            merged_tree.verdict
            in (EnumMergedTreeVerdict.NEEDS_CHECK, EnumMergedTreeVerdict.SUPERSEDED)
            and p.merged_tree is not None
        ):
            _dispatch_merged_tree(t, p, p.merged_tree.base_head)
        return
    undeclared = _liveness_undeclared(p)
    if undeclared:
        t.skips[p.pr] = EnumLandingLandSkipReason.LIVENESS_UNDECLARED
        t.liveness_files[p.pr] = undeclared
        return
    if p.runtime:
        in_open_companion = any(
            c.state is EnumLandingPrState.OPEN
            and c.pr not in t.closing
            and any(m.pr == p.pr for m in c.members)
            for c in t.comps.values()
        )
        if in_open_companion:
            t.skips[p.pr] = EnumLandingLandSkipReason.COMPANION_MEMBER
            return
        if t.token is None:
            t.token = p.pr
        elif t.token != p.pr:
            t.skips[p.pr] = EnumLandingLandSkipReason.TOKEN_HELD
            return
    t.emit(
        ModelLandingAction(
            kind=EnumLandingActionKind.MERGE, subject=p.pr, head_sha=p.head_sha
        )
    )


def _liveness_undeclared(p: ModelLandingPrFacts) -> tuple[str, ...]:
    """The undeclared installer sources a liveness read made on this exact head names (OMN-23529).

    An unreadable read, a read of another head and an absent read hold nothing.
    """
    fact = p.liveness
    if fact is None or fact.read is not EnumLivenessRead.READ:
        return ()
    if fact.head_sha != p.head_sha:
        return ()
    return tuple(sorted(set(fact.undeclared_sources)))


def _liveness_unread(t: _Tick) -> tuple[ModelLandingLivenessUnread, ...]:
    """Open PRs whose liveness read was not made: unreadable, of another head, or absent where expected."""
    rows: list[ModelLandingLivenessUnread] = []
    for p in sorted(t.prs.values(), key=lambda p: p.pr):
        if p.state is not EnumLandingPrState.OPEN:
            continue
        fact = p.liveness
        if fact is None:
            if t.facts.policy.liveness_read_expected:
                rows.append(
                    ModelLandingLivenessUnread(
                        pr=p.pr, head_sha=p.head_sha, detail="no liveness read"
                    )
                )
            continue
        if fact.read is EnumLivenessRead.UNREADABLE:
            detail = fact.detail
        elif fact.head_sha != p.head_sha:
            detail = f"liveness read of another head {fact.head_sha}"
        else:
            continue
        rows.append(
            ModelLandingLivenessUnread(pr=p.pr, head_sha=p.head_sha, detail=detail)
        )
    return tuple(rows)


def _stale_cancelled(p: ModelLandingPrFacts) -> bool:
    """BLOCKED with cancelled check copies and no failed check: a stale copy holds it."""
    return (
        p.merge_state is EnumLandingMergeState.BLOCKED
        and p.ci is not EnumLandingCi.PENDING
        and bool(p.cancelled_checks)
        and not p.red_checks
    )


def _carries_lab_line(p: ModelLandingPrFacts) -> bool:
    """The PR's newest Lab line names this exact head."""
    return p.lab_line is not None and p.lab_line.named_head == p.head_sha


def _refresh_stale_cancelled(
    t: _Tick, p: ModelLandingPrFacts, rec: ModelLandingPrRecord
) -> None:
    """One update-branch per head, at most ``max_stale_refreshes`` per PR; never a worker.

    A merge-queue base takes none (OMN-20497): the PR is named degraded at once. Nor does a head its newest Lab line
    names (OMN-27903): no check of it failed, so no base repair allows a new head, which would void the Lab line.
    """
    if p.head_sha in rec.update_heads:  # refreshed already: wait for the new head
        return
    if (
        p.merge_queue
        or _carries_lab_line(p)
        or rec.stale_refreshes >= t.facts.policy.max_stale_refreshes
    ):
        t.degraded.append(
            ModelLandingDegraded(
                reason=EnumLandingDegradedReason.STALE_REFRESH_EXHAUSTED,
                subject=p.pr,
            )
        )
        return
    t.put_record(
        p.pr,
        update_heads=(*rec.update_heads, p.head_sha),
        stale_refreshes=rec.stale_refreshes + 1,
    )
    t.emit(
        ModelLandingAction(
            kind=EnumLandingActionKind.UPDATE_BRANCH, subject=p.pr, head_sha=p.head_sha
        )
    )


def _park_degraded(t: _Tick, pr: str) -> None:
    rec = t.record_of(pr)
    # A live cause claimant owns its members' next step too. A persisted
    # assignment is accountability, never a new lease or a dispatch exclusion.
    claimed = sorted(
        (
            cause
            for cause in t.causes.values()
            if _owned(t, cause) and any(member.pr == pr for member in cause.members)
        ),
        key=lambda cause: cause.key,
    )
    owner = (
        _cause_exhaustion_owner(t, claimed[0])
        if claimed
        else _accountable_owner(t, rec.exhaustion_owner)
    )
    t.put_record(pr, exhaustion_owner=owner)
    t.degraded.append(
        ModelLandingDegraded(
            reason=EnumLandingDegradedReason.ESCALATION_EXHAUSTED,
            subject=pr,
            owner=owner,
        )
    )


def _brief_class(p: ModelLandingPrFacts, ladder: int) -> EnumLandingBriefClass | None:
    if p.merge_state is EnumLandingMergeState.CONFLICTING:
        return (
            EnumLandingBriefClass.CONFLICT_MECHANICAL
            if ladder == 0
            else EnumLandingBriefClass.CONFLICT_SUBSTANTIVE
        )
    if p.ci is EnumLandingCi.RED:
        if p.runtime:
            return EnumLandingBriefClass.RUNTIME
        if p.red_class is EnumLandingRedClass.CASCADE:
            return EnumLandingBriefClass.CASCADE_RED
        return EnumLandingBriefClass.REAL_RED
    if p.merge_state is EnumLandingMergeState.BEHIND and not p.merge_queue:
        return EnumLandingBriefClass.BEHIND
    return None


def _red_from_older_base(t: _Tick, p: ModelLandingPrFacts) -> bool:
    """A red head whose reds the base has since fixed and whose branch lacks that base.

    web-app#496 at head ba2e4454 read red on ``pnpm audit`` and ``CI Summary``
    from a minimatch advisory that web-app#497 fixed on dev (4d99e96) after the
    branch was cut; the PR touched no package file, so lease 28879 and lease
    28915 each wrote ``blocked reason=nothing_to_fix`` and the branch was never
    updated. The head is red from its base when it lacks the base's newest head,
    it has at least one red check outside the follower checks, at least one of
    those is green on that base head, and none is a red of its own.

    Only the reds that count are judged (RULING 2026-11-20T14:09:54Z: decide on
    the base branch's required contexts): a repo whose required contexts are read
    (``base_required_checks``) counts its required reds plus the reds the base
    head also fails; a repo whose required contexts are unread counts every red.
    A counted red that the base also fails is base-identical, so no branch of
    this PR could fix it: it is set aside rather than blocking the update
    (omnimarket#6486 read red on the dependency scan, green on dev, and on the
    Delegation Health Check, red on dev too, and was never refreshed). A counted
    red that is neither green nor red on the base is unread, the PR's own. A repo
    whose base head or green checks are unread, a conflicting head and a head
    with a red of its own keep the worker path.

    A head its newest Lab line names is red from its base only with ``base_repaired``
    (OMN-27903): the update makes a new head, which voids the Lab line.
    """
    if (
        p.ci is not EnumLandingCi.RED
        or not p.lacks_base_head
        or p.merge_state is EnumLandingMergeState.CONFLICTING
        or p.red_class is not EnumLandingRedClass.PRODUCT
        or (_carries_lab_line(p) and not p.base_repaired)
    ):
        return False
    repo = repo_of(p.pr)
    if _base_head(t, repo) is None:
        return False
    followers = set(t.facts.policy.cluster_excluded_checks)
    fixable = [c for c in p.red_checks if c not in followers]
    green = _repo_checks(t.facts.base_green_checks, repo)
    base_red = _repo_checks(t.facts.base_red_checks, repo)
    required = (
        _repo_checks(t.facts.base_required_checks, repo)
        if any(rc.repo == repo for rc in t.facts.base_required_checks)
        else None
    )
    counted = [c for c in fixable if required is None or c in required or c in base_red]
    if not counted:
        return False
    return any(c in green for c in counted) and all(
        c in green or c in base_red for c in counted
    )


def _repo_checks(rows: tuple[ModelLandingRepoChecks, ...], repo: str) -> set[str]:
    return {check for row in rows if row.repo == repo for check in row.checks}


def _cross_repo_owner(t: _Tick, p: ModelLandingPrFacts) -> str | None:
    """The open change in another repository that every fixable red of this PR waits on.

    OMN-23345: the manifest repository change #1531 removed the lab-manifest entries before its
    infra half, omnibase_infra#5810, had merged; every omnibase_infra PR then read
    red on the parity check, and the controller leased one worker after another on
    PRs whose red no branch of theirs could fix (about twenty ``nothing_to_fix``
    results from 12:15Z). Once the red is named as another repository's change
    (``cross_repo_causes``) and that change reads open, a worker on this PR can
    only find nothing to fix. The owner is named instead. A red check not named,
    an owner that is this PR, merged, closed or unread, or a follower-only red
    leaves the worker path: the controller fails open, never on a guess.
    """
    if p.ci is not EnumLandingCi.RED or not p.red_checks:
        return None
    followers = set(t.facts.policy.cluster_excluded_checks)
    fixable = sorted({c for c in p.red_checks if c not in followers})
    if not fixable:
        return None
    owner_of: dict[str, str] = {}
    for cause in t.facts.cross_repo_causes:
        owner = t.prs.get(cause.owner)
        if (
            cause.owner == p.pr
            or owner is None
            or owner.state is not EnumLandingPrState.OPEN
        ):
            continue
        owner_of.setdefault(cause.check, cause.owner)
    if not all(check in owner_of for check in fixable):
        return None
    return owner_of[fixable[0]]


def _hold_for_cross_repo_owner(
    t: _Tick, p: ModelLandingPrFacts, rec: ModelLandingPrRecord
) -> bool:
    """True while a worker would only find another repository's change to wait for.

    Records ``blocked_on`` once per owner and head state, naming the owner on the
    recorded outcome. When the owner is gone (merged, closed, unread) the record
    is cleared so the ordinary path, a branch update, a rerun or a worker, resumes.
    """
    owner = _cross_repo_owner(t, p)
    if owner is None:
        if rec.cross_repo_owner is not None:
            t.put_record(
                p.pr,
                outcome=None,
                reason=EnumLandingOutcomeReason.NONE,
                blocker_fingerprint="",
                cross_repo_owner=None,
                ladder_index=0,
                awaiting_head=None,
            )
        return False
    if (
        rec.cross_repo_owner != owner
        or rec.outcome is not EnumLandingOutcome.BLOCKED_ON
    ):
        _record(t, p.pr, None, EnumLandingOutcome.BLOCKED_ON, owner=owner)
        t.put_record(p.pr, cross_repo_owner=owner)
    return True


def _update_behind(t: _Tick, p: ModelLandingPrFacts, rec: ModelLandingPrRecord) -> bool:
    """Update once per head, or retry one observed transient response after backoff.

    True also means waiting for the backoff: that response is not a reason to
    spend a worker. Unknown refusals retain the existing behind-worker path. A
    red head that lacks a base which already passes its reds is updated the
    same way (see ``_red_from_older_base``), before any worker or rerun.

    A merge-queue base takes no update at all, red or green, queued or not
    (OMN-19998, OMN-20497): the queue tests each entry on the current base, so an
    update buys a push and a full CI run for nothing. A conflict is worked by a
    fix worker, and so is a head red only for want of a base fix, which the queue
    cannot take.
    """
    if p.merge_queue:
        return False
    behind = p.merge_state is EnumLandingMergeState.BEHIND
    from_older_base = not behind and _red_from_older_base(t, p)
    if not behind and not from_older_base:
        return False
    base_head = _base_head(t, repo_of(p.pr))
    # A red head is updated once per base head: a new head of the same PR that
    # still lacks a base head it was already updated onto is not updated again.
    if (
        from_older_base
        and p.head_sha not in rec.update_heads
        and base_head in rec.update_base_heads
    ):
        return False
    retry_at = None
    if p.head_sha in rec.update_heads:
        failures = [
            f.at
            for f in t.facts.update_no_new_commits
            if f.pr == p.pr and f.head_sha == p.head_sha and f.at <= t.now
        ]
        if not failures:
            return False
        retry_at = max(failures)
        if (
            rec.update_no_new_commits_at is not None
            and retry_at <= rec.update_no_new_commits_at
        ) or t.now < retry_at + timedelta(seconds=t.facts.policy.update_retry_seconds):
            return True
    t.put_record(
        p.pr,
        update_heads=tuple(sorted({*rec.update_heads, p.head_sha})),
        update_base_heads=tuple(
            sorted({*rec.update_base_heads, *([base_head] if base_head else [])})
        ),
        update_no_new_commits_at=retry_at,
    )
    t.emit(
        ModelLandingAction(
            kind=EnumLandingActionKind.UPDATE_BRANCH, subject=p.pr, head_sha=p.head_sha
        )
    )
    return True


def _shared_verdict_refs(
    t: _Tick, p: ModelLandingPrFacts, rec: ModelLandingPrRecord
) -> tuple[ModelLandingVerdictRerun, ...]:
    """The newest green check verdicts not yet rerun on this member head."""
    if p.ci is not EnumLandingCi.RED:
        return ()
    # A snapshot may contain verdict history: only its newest observation for
    # a check counts, so a newer red verdict cannot revive an older green one.
    newest: dict[str, ModelLandingSharedCheckVerdict] = {}
    for verdict in t.facts.shared_check_verdicts:
        if verdict.repo != repo_of(p.pr) or verdict.at > t.now:
            continue
        previous = newest.get(verdict.check)
        rank = (verdict.at, not verdict.green, verdict.verdict_id)
        if previous is None or rank > (
            previous.at,
            not previous.green,
            previous.verdict_id,
        ):
            newest[verdict.check] = verdict
    owed = [
        ModelLandingVerdictRerun(
            head_sha=p.head_sha, check=check, verdict_id=verdict.verdict_id
        )
        for check, verdict in sorted(newest.items())
        if check in p.red_checks and verdict.green
    ]
    return tuple(ref for ref in owed if ref not in rec.verdict_reruns)


def _shared_verdict_rerun(
    t: _Tick, p: ModelLandingPrFacts, rec: ModelLandingPrRecord
) -> bool:
    """A green external verdict earns one rerun per (member head, check, verdict)."""
    owed = _shared_verdict_refs(t, p, rec)
    if not owed:
        return False
    t.put_record(
        p.pr,
        verdict_reruns=tuple(
            sorted(
                (*rec.verdict_reruns, *owed),
                key=lambda ref: (ref.head_sha, ref.check, ref.verdict_id),
            )
        ),
        rerun_heads=tuple(sorted({*rec.rerun_heads, p.head_sha})),
    )
    if not any(
        a.kind is EnumLandingActionKind.RERUN
        and a.subject == p.pr
        and a.head_sha == p.head_sha
        for a in (*t.actions, *t.observed)
    ):
        t.emit(
            ModelLandingAction(
                kind=EnumLandingActionKind.RERUN, subject=p.pr, head_sha=p.head_sha
            )
        )
    return True


_REF_PATTERN = re.compile(r"[A-Za-z0-9_.-]+#[0-9]+")


def _short_ref(ref: str) -> str:
    """``repo#n`` of a ref given as ``owner/repo#n`` or ``repo#n``."""
    return ref.rpartition("/")[2]


def _has_open_pr_blocker(p: ModelLandingPrFacts, moved: str | None) -> bool:
    """Hold an individual worker even before a worker has judged the blocker.

    A PR blocker carries its head. Issue and ledger refs without a head still
    follow the external judgement rules, including their expiry. ``moved`` is
    the upstream a worker waited on that has since moved: it holds no longer.
    """
    own = _short_ref(p.pr).lower()
    return any(
        b.head_sha is not None
        and b.state.lower() == "open"
        and _REF_PATTERN.fullmatch(ref := _short_ref(b.ref))
        and ref.lower() != own
        and ref != moved
        for b in p.blocker_refs
    )


def _external_judgement_stands(t: _Tick, p: ModelLandingPrFacts) -> bool:
    """A worker judged an external blocker at this head and it still stands (OMN-22921).

    The controller's worker gate ``external:<ref>``: the judgement is at this very head, its kind is a
    declared one, the ref names another pull request or issue that ``blocker_refs`` reads open, and the
    kind is unbounded or the judgement is younger than the policy's ``external_gate_hours``. An unknown
    ref gates nothing. Omnimemory 713 (recorded 2026-11-11): judged against 725, open; the controller held
    it while the node dispatched a worker for a hygiene red no worker can fix.
    """
    policy = t.facts.policy
    own = _short_ref(p.pr)
    for judged in p.external_judged:
        ref = _short_ref(judged.ref)
        if (
            judged.head_sha != p.head_sha
            or judged.kind not in policy.external_blocker_kinds
            or ref == own
            or _REF_PATTERN.fullmatch(ref) is None
            or not any(
                _short_ref(b.ref) == ref and b.state.lower() == "open"
                for b in p.blocker_refs
            )
        ):
            continue
        if judged.kind in policy.external_blocker_unbounded_kinds:
            return True
        if t.now - judged.judged_at < timedelta(hours=policy.external_gate_hours):
            return True
    return False


def _open_upstream(
    t: _Tick, p: ModelLandingPrFacts, ref: str
) -> ModelLandingUpstreamHold | None:
    """``ref`` and its head as this tick reads them while it is open, else None.

    The tick's own pull requests are read first; one it does not carry is read from ``blocker_refs``.
    A ref with no head read is None: nothing could show it moved.
    """
    short = _short_ref(ref)
    upstream = next((x for x in t.prs.values() if _short_ref(x.pr) == short), None)
    if upstream is not None:
        head = upstream.head_sha if upstream.state is EnumLandingPrState.OPEN else None
    else:
        head = next(
            (
                b.head_sha
                for b in p.blocker_refs
                if _short_ref(b.ref) == short and b.state.lower() == "open"
            ),
            None,
        )
    return None if head is None else ModelLandingUpstreamHold(ref=short, head_sha=head)


def _upstream_hold_of(
    t: _Tick,
    pr: str,
    result: ModelLandingWorkerResult,
    outcome: EnumLandingOutcome,
) -> ModelLandingUpstreamHold | None:
    """The upstream change the last worker's ``upstream_open`` result waits on, if read open with a head.

    Any other result gives None, and the caller keeps a hold that still stands.
    """
    p = t.prs.get(pr)
    ref = _short_ref(result.blocker_ref or "")
    if (
        p is None
        or outcome is not EnumLandingOutcome.EXTERNAL_BLOCKER
        or result.blocker_kind is not EnumLandingExternalBlockerKind.UPSTREAM_OPEN
        or ref == _short_ref(pr)
        or _REF_PATTERN.fullmatch(ref) is None
    ):
        return None
    return _open_upstream(t, p, ref)


def _upstream_hold_stands(t: _Tick, p: ModelLandingPrFacts) -> bool:
    """The last worker ended ``upstream_open`` and that upstream has not moved (OMN-26208).

    It moves when it gets a new head or is no longer read open, which is where a merged one goes.
    Neither a new head of the held pull request nor the controller dropping its own memory of the
    ref ends the hold. The record keeps an ended hold until the next worker is sent, which clears it.
    Neither sending a worker nor reading a result that names no upstream drops a hold that stands.
    """
    hold = t.record_of(p.pr).upstream_hold
    return hold is not None and _open_upstream(t, p, hold.ref) == hold


def _moved_upstream(t: _Tick, p: ModelLandingPrFacts) -> str | None:
    """The upstream the last worker waited on, once it has moved (OMN-26208), else None."""
    hold = t.record_of(p.pr).upstream_hold
    if hold is None or _upstream_hold_stands(t, p):
        return None
    return hold.ref


def _cause_pr_dirty_watch(t: _Tick, p: ModelLandingPrFacts) -> None:
    """A shared-red cause PR whose head stays DIRTY past the window raises one MSG per head.

    omnimarket#6486 read DIRTY five times, each rebase re-hashing 70 contracts, and the
    stall was read as the release chain's for an hour. The first tick that reads the head
    CONFLICTING dates it; a head that reads CONFLICTING for longer than
    ``policy.cause_pr_dirty_msg_seconds`` emits one ``escalate_operator`` (the typed
    operator MSG the park already uses) keyed on that head, and the head is then on
    record so no later tick repeats it. A head that stops reading CONFLICTING clears the
    date; a new head starts its own.
    """
    if p.state is not EnumLandingPrState.OPEN or not p.shared_red_cause:
        return
    rec = t.record_of(p.pr)
    if p.merge_state is not EnumLandingMergeState.CONFLICTING:
        if rec.conflict_since is not None or rec.conflict_head is not None:
            t.put_record(p.pr, conflict_since=None, conflict_head=None)
        return
    if rec.conflict_head != p.head_sha or rec.conflict_since is None:
        rec = t.put_record(p.pr, conflict_head=p.head_sha, conflict_since=t.now)
    window = timedelta(seconds=t.facts.policy.cause_pr_dirty_msg_seconds)
    assert rec.conflict_since is not None
    if t.now - rec.conflict_since <= window or p.head_sha in rec.dirty_msg_heads:
        return
    t.put_record(p.pr, dirty_msg_heads=(*rec.dirty_msg_heads, p.head_sha))
    t.emit(
        ModelLandingAction(
            kind=EnumLandingActionKind.ESCALATE_OPERATOR,
            subject=p.pr,
            owner=t.facts.policy.exhaustion_owner,
            members=(ModelLandingMemberRef(pr=p.pr, head_sha=p.head_sha),),
            dedupe_key=f"{p.pr}@{p.head_sha}:dirty",
        )
    )


# A person's pause or a live lane: the PR is not unworked while one of these stands.
_UNWORKED_CLOCK_STOPS = frozenset(
    {
        EnumLandingSuspension.HOLD,
        EnumLandingSuspension.DO_NOT_LAND,
        EnumLandingSuspension.DRAFT,
        EnumLandingSuspension.OWNED,
    }
)


def _date_unworked_red(
    t: _Tick, p: ModelLandingPrFacts, suspensions: tuple[EnumLandingSuspension, ...]
) -> None:
    """Start or clear the clock of a red head that is updated instead of worked (OMN-28126).

    It starts at a red head a base update is owed to (behind, or red from an older
    base) and runs across the heads an update makes, pending ones included.
    """
    rec = t.record_of(p.pr)
    if (
        p.ci is EnumLandingCi.GREEN
        or p.collaborator
        or p.pr in t.leases
        or _UNWORKED_CLOCK_STOPS.intersection(suspensions)
    ):
        if rec.unworked_red_since is not None:
            t.put_record(p.pr, unworked_red_since=None)
    elif (
        rec.unworked_red_since is None
        and p.ci is EnumLandingCi.RED
        and (
            p.merge_state is EnumLandingMergeState.BEHIND or _red_from_older_base(t, p)
        )
    ):
        t.put_record(p.pr, unworked_red_since=t.now)


def _unworked_past_bound(t: _Tick, p: ModelLandingPrFacts) -> bool:
    since = t.record_of(p.pr).unworked_red_since
    return (
        p.ci is EnumLandingCi.RED
        and since is not None
        and t.now - since > timedelta(seconds=t.facts.policy.unworked_red_seconds)
    )


def _running_under_ended_lease(t: _Tick, p: ModelLandingPrFacts) -> bool:
    """A red head with a required check still running as its lease ends (OMN-27211).

    The caller gathered these facts under the lease and left its gate for running
    checks off. A required context that has neither passed, failed nor been
    cancelled has not finished. The next tick's facts carry the caller's gate.
    """
    if p.pr not in t.lease_ended or p.ci is not EnumLandingCi.RED:
        return False
    finished = {*p.passed_checks, *p.red_checks, *p.cancelled_checks}
    return bool(set(p.required_contexts or ()) - finished)


def _product_pr(t: _Tick, p: ModelLandingPrFacts) -> None:
    if p.state is not EnumLandingPrState.OPEN:
        return
    suspensions = t.suspensions.get(p.pr, p.suspensions)
    _date_unworked_red(t, p, suspensions)
    # An already armed green head owned by the controller still needs its
    # strict-base refresh. Every other suspension, collaborator, parent or
    # live lease retains its ordinary exclusion; ownership still gates merge.
    if (
        suspensions == (EnumLandingSuspension.OWNED,)
        and p.ci is EnumLandingCi.GREEN
        and p.auto_merge_head == p.head_sha
        and not p.collaborator
        and not p.open_parents
        and p.pr not in t.leases
    ):
        _update_behind(t, p, t.record_of(p.pr))
    if suspensions or p.collaborator:
        t.skips[p.pr] = _held_reason(suspensions)
        return
    pr = p.pr
    fp = t.fingerprint(pr)
    rec = t.record_of(pr)
    lease = t.leases.get(pr)
    parked = False
    if rec.parked_head is not None:
        if _parked_pr(t, p):
            parked = True
            _park_degraded(t, pr)
        elif lease is None:
            rec = t.put_record(
                pr,
                parked_head=None,
                parked_fingerprint="",
                ladder_index=0,
                exhaustion_owner=None,
                **_NO_BLOCKED,
            )
    if lease is not None:
        # PinMerge: under a live lease, merge only the verified head
        if rec.awaiting_head == p.head_sha and _mergeable(p) and not p.open_parents:
            _merge(t, p)
        else:
            t.skips[p.pr] = (
                EnumLandingLandSkipReason.OPEN_PARENTS
                if p.open_parents
                else EnumLandingLandSkipReason.LEASED
            )
        return
    if _running_under_ended_lease(t, p):
        return
    needs_worker = (
        p.ci is EnumLandingCi.RED or p.merge_state is EnumLandingMergeState.CONFLICTING
    )
    if p.open_parents:  # R3: only chain roots move
        t.skips[pr] = EnumLandingLandSkipReason.OPEN_PARENTS
        if needs_worker and (
            rec.outcome is not EnumLandingOutcome.BLOCKED_ON
            or rec.blocker_fingerprint != fp
        ):
            _record(t, pr, None, EnumLandingOutcome.BLOCKED_ON)
        return
    if _unworked_past_bound(t, p):
        # OMN-28126: the worker goes first; the update stays when nothing else can.
        sent = len(t.actions) + len(t.observed)
        _land_or_work(t, p, rec, fp, parked)
        if len(t.actions) + len(t.observed) == sent:
            _update_behind(t, p, t.record_of(pr))
        return
    if _update_behind(t, p, rec):
        return
    _land_or_work(t, p, rec, fp, parked)


def _land_or_work(
    t: _Tick,
    p: ModelLandingPrFacts,
    rec: ModelLandingPrRecord,
    fp: str,
    parked: bool,
) -> None:
    """Everything a free chain root may get after its base update."""
    pr = p.pr
    needs_worker = (
        p.ci is EnumLandingCi.RED or p.merge_state is EnumLandingMergeState.CONFLICTING
    )
    if _mergeable(p):
        _merge(t, p)
        return
    if _stale_cancelled(p):
        _refresh_stale_cancelled(t, p, rec)
        return
    if _shared_verdict_rerun(t, p, rec):
        return
    if _hold_for_cross_repo_owner(t, p, rec):
        return
    rec = t.record_of(pr)
    suppressed = rec.outcome in BLOCKED_OUTCOMES and rec.blocker_fingerprint == fp
    if suppressed or parked:
        return
    if needs_worker and _external_judgement_stands(t, p):
        return  # a worker judged an external blocker at this head and it still stands: no worker
    if (
        p.ci is EnumLandingCi.RED
        and p.red_class in RERUNNABLE_RED_CLASSES
        and p.head_sha not in rec.rerun_heads
    ):
        t.put_record(pr, rerun_heads=(*rec.rerun_heads, p.head_sha))
        t.emit(
            ModelLandingAction(
                kind=EnumLandingActionKind.RERUN, subject=pr, head_sha=p.head_sha
            )
        )
        return
    if needs_worker and _upstream_hold_stands(t, p):
        return
    if pr in t.suppressed:  # a member of a leased, fixing or owned parked cause
        return
    if _brief_class(p, rec.ladder_index) is None:
        return
    if rec.awaiting_head is not None:
        failed = (
            rec.awaiting_head == p.head_sha
            and p.ci is EnumLandingCi.RED
            and bool(set(p.red_checks) & set(rec.attempt_red_checks))
        )
        if failed:  # the fix did not fix it: a failed attempt escalates (R1)
            _escalate(t, pr)
            rec = t.record_of(pr)
            if rec.parked_head is not None:
                _park_degraded(t, pr)
                return
        else:  # a new red on a new head is a first attempt
            rec = t.put_record(pr, awaiting_head=None, ladder_index=0)
    brief_class = _brief_class(p, rec.ladder_index)
    if brief_class is not None:
        _try_dispatch(t, pr, brief_class, p.head_sha, p.red_checks)


# The order a held PR's reason is named in: a person's hold first, the gate last.
_HELD_ORDER: tuple[tuple[EnumLandingSuspension, EnumLandingLandSkipReason], ...] = (
    (EnumLandingSuspension.HOLD, EnumLandingLandSkipReason.HOLD),
    (EnumLandingSuspension.DO_NOT_LAND, EnumLandingLandSkipReason.DO_NOT_LAND),
    (EnumLandingSuspension.DRAFT, EnumLandingLandSkipReason.DRAFT),
    # An unread frozen base holds the row; its base_unread suspension says why (OMN-28008).
    (EnumLandingSuspension.BASE_UNREAD, EnumLandingLandSkipReason.HOLD),
    (EnumLandingSuspension.OWNED, EnumLandingLandSkipReason.OWNED),
    (EnumLandingSuspension.GATE, EnumLandingLandSkipReason.GATE),
)


def _held_reason(
    suspensions: tuple[EnumLandingSuspension, ...],
) -> EnumLandingLandSkipReason:
    for suspension, reason in _HELD_ORDER:
        if suspension in suspensions:
            return reason
    return EnumLandingLandSkipReason.COLLABORATOR


def _gate_released(t: _Tick, p: ModelLandingPrFacts) -> bool:
    """A gate whose every reason's premise is a red head holds nothing on a green,
    CLEAN head once it is older than ``stale_gate_seconds`` (two ticks)."""
    return (
        EnumLandingSuspension.GATE in p.suspensions
        and set(p.gate_reasons) <= STALE_WHEN_GREEN_GATE_REASONS
        and _mergeable(p)
        and p.gate_since is not None
        and t.now - p.gate_since > timedelta(seconds=t.facts.policy.stale_gate_seconds)
    )


def _effective_suspensions(t: _Tick) -> None:
    for p in t.prs.values():
        if p.state is EnumLandingPrState.OPEN and _gate_released(t, p):
            t.released.add(p.pr)
            t.suspensions[p.pr] = tuple(
                s for s in p.suspensions if s is not EnumLandingSuspension.GATE
            )
        else:
            t.suspensions[p.pr] = p.suspensions


def _merged_heads(actions: Iterable[ModelLandingAction]) -> set[tuple[str, str | None]]:
    return {
        (a.subject, a.head_sha)
        for a in actions
        if a.kind is EnumLandingActionKind.MERGE
    }


def land_coverage_gaps(
    facts: ModelLandingFacts, decision: ModelLandingDecision
) -> tuple[str, ...]:
    """The open, green, CLEAN PRs with neither a merge on their head nor a named skip.

    Every path of ``_product_pr`` that does not merge an open, green, CLEAN PR
    records a named skip (a suspension or collaborator, a lease, an open parent,
    a companion, the token), so a gap is a defect in this module, not a fleet
    state the caller can produce.
    """
    return _uncovered(
        facts.prs,
        _merged_heads((*decision.actions, *decision.observed_actions)),
        {(s.pr, s.head_sha) for s in decision.land_skips},
    )


def _tick_coverage_gaps(
    t: _Tick, merged: set[tuple[str, str | None]]
) -> tuple[str, ...]:
    """``land_coverage_gaps`` read off the tick, before any decision is built."""
    return _uncovered(
        t.prs.values(), merged, {(pr, t.prs[pr].head_sha) for pr in t.skips}
    )


def _uncovered(
    prs: Iterable[ModelLandingPrFacts],
    merged: set[tuple[str, str | None]],
    named: set[tuple[str, str]],
) -> tuple[str, ...]:
    return tuple(
        sorted(
            p.pr
            for p in prs
            if p.state is EnumLandingPrState.OPEN
            and _mergeable(p)
            and (p.pr, p.head_sha) not in merged
            and (p.pr, p.head_sha) not in named
        )
    )


class LandingLeaseTableError(RuntimeError):
    """The reducer's lease table and the controller's state disagree on a lease.

    Raised, like ``LandingCoverageError``, instead of returning a decision built on a
    state the two halves read differently: the caller acts on nothing from that tick.
    """


class LandingCoverageError(RuntimeError):
    """A green, CLEAN, open PR left this tick with no merge and no named reason.

    The contract's declared failure outcome: ``decide_landing`` raises it instead
    of returning a decision that silently drops a PR. It is a pure function of the
    facts (same facts, same raise, no side effect), and runtime dispatch reports it
    on the contract's failure terminal event, so the caller acts on nothing.
    """


@cache
def _priority_rules() -> ModelPriorityRules:
    """The lane priority classes, highest first, defined once in the lab placement contract."""
    return load_priority_rules()


def _class_rank(p: ModelLandingPrFacts) -> int:
    """Where the PR's lane priority class stands in the contract's order; 0 is first."""
    rules = _priority_rules()
    cls = p.priority_class
    if cls not in rules.classes:
        cls = rules.factory_class if p.process_fix else rules.classes[-1]
    return rules.classes.index(str(cls))


def _cause_fix_prs(t: _Tick) -> set[str]:
    """The PRs that are the fix a shared cause is waiting on."""
    return {
        rec.fix_ref
        for rec in t.causes.values()
        if rec.fix_ref and rec.outcome is EnumLandingOutcome.CAUSE_FIX_SUBMITTED
    }


def _priority(
    t: _Tick, p: ModelLandingPrFacts, cause_fixes: set[str]
) -> tuple[bool, bool, bool, int, int, datetime, str]:
    """R4: a shared-red cause PR first, green and mergeable, a cause fix, chain root by PRs unblocked, lane priority class, age.

    A PR flagged ``shared_red_cause`` is decided before every other PR on the tick, so
    it takes the lease, the runtime token and the worker slots first: the PRs held red by
    the shared cause cannot take them from the PR that fixes it (omnimarket#6486).
    """
    unblocks = sum(
        1
        for q in t.prs.values()
        if q.state is EnumLandingPrState.OPEN and p.pr in q.parents
    )
    return (
        not p.shared_red_cause,
        not _mergeable(p),
        p.pr not in cause_fixes,
        -unblocks,
        _class_rank(p),
        p.created_at,
        p.pr,
    )


# ---------------------------------------------------------------------- tick
def decide_landing(facts: ModelLandingFacts) -> ModelLandingDecision:
    """One tick: facts and the controller's last state in, actions and next state out."""
    facts, non_required_red, required_unread = scope_to_required(facts)
    state = facts.state
    t = _Tick(
        non_required_red=non_required_red,
        required_unread=required_unread,
        facts=facts,
        now=facts.observed_at,
        prs={p.pr: p for p in facts.prs},
        comps={c.pr: c for c in facts.companions},
        leases={le.pr: le for le in sorted(state.leases, key=lambda le: le.pr)},
        records={r.pr: r for r in state.records},
        rebuilds={r.key: r for r in state.rebuilds},
        uncovered={u.pr: u for u in state.uncovered},
        bridge=LandingLeaseBridge(
            state.leases, state.revoked_lease_ids, state.next_lease_id
        ),
        draining=set(state.draining_repos) | set(facts.drain_requested),
        observe=set(state.observe_only_repos),
        token=state.token_holder,
        close_requested=set(state.close_requested),
        causes={c.key: c for c in state.causes},
        hold=set(facts.fixer_hold),
        hold_released=set(facts.fixer_hold_released_prs),
    )
    _effective_suspensions(t)
    holder = t.prs.get(t.token) if t.token is not None else None
    if t.token is not None and (
        holder is None
        or holder.state is not EnumLandingPrState.OPEN
        or t.suspensions[holder.pr]
        or holder.collaborator
    ):
        t.token = None  # R6: freed first, the tick its holder left
    for result in sorted(facts.results, key=lambda r: (r.lease_id, r.pr)):
        _read_result(t, result)
    for pr in sorted(t.leases):
        _observe_lease(t, t.leases[pr])
    _drain(t)
    _eligibility_reruns(t)
    _advance_rebuilds(t)
    for comp in sorted(t.comps.values(), key=lambda c: c.pr):
        if comp.state is EnumLandingPrState.OPEN:
            _companion(t, comp)
    _cover(t)
    _advance_causes(t)
    _form_causes(t)
    _dispatch_causes(t)
    cause_fixes = _cause_fix_prs(t)
    for p in sorted(t.prs.values(), key=lambda p: _priority(t, p, cause_fixes)):
        _cause_pr_dirty_watch(t, p)
        _product_pr(t, p)
    # The tick is local to this call: a raise here leaves no decision, no
    # action and no state behind, so the caller has nothing to act on.
    merged = _merged_heads((*t.actions, *t.observed))
    gaps = _tick_coverage_gaps(t, merged)
    if gaps:
        raise LandingCoverageError(
            f"green, CLEAN PRs with no merge and no named reason: {', '.join(gaps)}"
        )
    return _decision(t, _land_skips(t, merged))


def _decision(
    t: _Tick, land_skips: tuple[ModelLandingLandSkip, ...]
) -> ModelLandingDecision:
    open_subjects = {
        s
        for s, subj in ((s, t.subject(s)) for s in t.records)
        if subj is None or subj.state is EnumLandingPrState.OPEN
    }
    records = tuple(
        t.records[pr]
        for pr in sorted(t.records)
        if pr in open_subjects or pr in t.leases
    )
    reruns = sorted({(e.pr, e.companion) for e in t.elig_reruns})
    # The lease table, not the handler, is the source of every lease's deadline, revoked flag
    # and recorded result, of the revoked ids and of the next lease id (OMN-24484).
    try:
        leases, revoked_lease_ids, next_lease_id = landing_from_table(
            t.bridge.table, {lease.lease_id: lease for lease in t.leases.values()}
        )
    except LeaseTableAdapterError as error:
        raise LandingLeaseTableError(str(error)) from error
    next_state = ModelLandingControllerState(
        last_tick=t.facts.tick,
        next_lease_id=next_lease_id,
        leases=leases,
        records=records,
        revoked_lease_ids=revoked_lease_ids,
        token_holder=t.token,
        draining_repos=tuple(sorted(t.draining)),
        observe_only_repos=tuple(sorted(t.observe)),
        rebuilds=tuple(t.rebuilds[k] for k in sorted(t.rebuilds)),
        uncovered=tuple(t.uncovered[pr] for pr in sorted(t.uncovered)),
        eligibility_reruns=tuple(
            ModelLandingEligibilityRerun(pr=pr, companion=c) for pr, c in reruns
        ),
        close_requested=tuple(sorted(t.close_next)),
        causes=tuple(
            t.causes[k] for k in sorted(t.causes) if _keep_cause(t, t.causes[k])
        ),
    )
    return ModelLandingDecision(
        tick=t.facts.tick,
        actions=tuple(t.actions),
        observed_actions=tuple(t.observed),
        recorded_outcomes=tuple(t.recorded),
        degraded=tuple(sorted(t.degraded, key=lambda d: (d.reason.value, d.subject))),
        violations=tuple(t.violations),
        companion_verdicts=tuple(t.verdicts),
        observe_only_refused=tuple(t.refused),
        gates=tuple(
            ModelLandingGateRow(
                pr=p.pr,
                head_sha=p.head_sha,
                reasons=p.gate_reasons,
                since=p.gate_since,
                released=p.pr in t.released,
            )
            for p in sorted(t.prs.values(), key=lambda p: p.pr)
            if p.state is EnumLandingPrState.OPEN
            and EnumLandingSuspension.GATE in p.suspensions
        ),
        land_skips=land_skips,
        liveness_unread=_liveness_unread(t),
        non_required_red=t.non_required_red,
        required_contexts_unread=t.required_unread,
        blocked_holds=tuple(t.blocked_holds),
        next_state=next_state,
    )


def _land_skips(
    t: _Tick, merged: set[tuple[str, str | None]]
) -> tuple[ModelLandingLandSkip, ...]:
    """The named skips of the open, green, CLEAN PRs with no merge on their head;
    a PR that is not green and CLEAN is not a landing candidate and gets no row."""
    rows: list[ModelLandingLandSkip] = []
    for pr in sorted(t.skips):
        p = t.prs[pr]
        if not _mergeable(p) or (pr, p.head_sha) in merged:
            continue
        reason = t.skips[pr]
        rows.append(
            ModelLandingLandSkip(
                pr=pr,
                head_sha=p.head_sha,
                reason=reason,
                gate_reasons=(
                    p.gate_reasons if reason is EnumLandingLandSkipReason.GATE else ()
                ),
                files=(
                    t.liveness_files.get(pr, ())
                    if reason is EnumLandingLandSkipReason.LIVENESS_UNDECLARED
                    else ()
                ),
            )
        )
    return tuple(rows)


class HandlerPrLandingDecision:
    """The landing decision: pure definition-B compute over one tick's facts."""

    def handle(self, request: ModelLandingFacts) -> ModelLandingDecision:
        """Decide one tick; raises ``LandingCoverageError`` (the contract's failure
        outcome) rather than return a decision that leaves a green, CLEAN PR unnamed."""
        return decide_landing(request)


__all__: list[str] = [
    "HandlerPrLandingDecision",
    "LandingCoverageError",
    "blocker_fingerprint",
    "decide_landing",
    "is_cause",
    "land_coverage_gaps",
    "rebuild_key",
    "repo_of",
]
