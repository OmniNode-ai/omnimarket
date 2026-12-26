# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one eligibility rule of the sprint closer. Every caller (the one-time triage and the workflow) calls this.

A ticket may close on one basis only: dod_verify ran the ticket's contract, no check of the run failed or was left
unrun, and every criterion the ticket labels is bound by a passing behaviour check that answers its falsifier
(``sprint_closer_falsifier``). A merged pull request naming the ticket finds the ticket and proves no criterion: it
is listed as evidence and the ticket is left with the refusal ``MERGED_NOT_PROVEN_RUNNING``, as the shared Done gate
refuses a merge with no runtime proof (OMN-22334). A SEEN RUNNING reading or a ticked box meets nothing either.

A requirement that begins "integrated:" is the exception (OMN-28327): no check answers it and it needs none bound;
only a lab reading does (``sprint_closer_lab_reading``). A requirement whose falsifier no bound check can be told to
answer is also answered by a second worker's reading that judges a passing behaviour check bound to it (OMN-28336).

``missing`` names each reason a ticket is left.
"""

from __future__ import annotations

from temporalio import workflow

# The package __init__ imports this module inside the Temporal workflow sandbox; the proof rules module runs git.
with workflow.unsafe.imports_passed_through():
    from omnimarket.handlers.runtime_proof_close_rules import MERGED_NOT_PROVEN_RUNNING

from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    answering_checks,
    describe_targets,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
    LabJudgment,
    judge_lab_readings,
    judge_second_readings,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
    with_recorded_runs as _with_recorded_runs,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCheckStatus,
    EnumCloserRefusal,
    EnumCloserVerdict,
    EnumFalsifierKind,
    EnumLabReadingHold,
    ModelEligibility,
    ModelTicketEvidence,
)


def decide_eligibility(ev: ModelTicketEvidence) -> ModelEligibility:
    ev = _with_recorded_runs(ev)
    missing: list[str] = []
    evidence: list[str] = []
    if not ev.criteria:
        missing.append(
            "the ticket labels no acceptance criterion (AC<n>), so nothing can be checked"
        )

    lab = judge_lab_readings(ev)
    second = judge_second_readings(ev)
    if ev.checks:
        bound: dict[str, list[str]] = {}
        for check in ev.checks:
            for label in check.binds:
                bound.setdefault(label, []).append(check.evidence_id)
            if check.lab_commands and check.status is not EnumCheckStatus.PASS:
                missing.append(f"lab check {check.evidence_id}: {check.detail}")
            elif check.status is EnumCheckStatus.PASS:
                where = f" from {ev.contract_ref}" if ev.contract_ref else ""
                binds = f" (binds {', '.join(check.binds)})" if check.binds else ""
                evidence.append(
                    f"lab check {check.evidence_id} answered by a recorded run{binds}{where}"
                    if check.lab_commands
                    else f"dod_verify check {check.evidence_id} passed{binds}{where}"
                )
            elif check.status is EnumCheckStatus.FAIL:
                missing.append(
                    f"dod_verify check {check.evidence_id} failed: {check.detail}".rstrip(
                        ": "
                    )
                )
            else:
                missing.append(
                    f"dod_verify check {check.evidence_id} did not run: {check.detail}".rstrip(
                        ": "
                    )
                )
        for label in ev.criteria:
            if label not in bound and label not in lab.labels:
                missing.append(
                    f"{label} is bound by no dod_verify check in the contract"
                )
        answered, unanswered = _falsifiers(ev, bound, second)
        evidence.extend(answered)
        missing.extend(unanswered)
    else:
        why = f" ({ev.contract_error})" if ev.contract_error else ""
        if ev.seen_running_error:
            missing.append(
                f"no dod_verify check ran{why} and the integration ledger could not be read ({ev.seen_running_error})"
            )
        elif not ev.seen_running:
            missing.append(
                f"no dod_verify check ran{why} and the integration ledger holds no SEEN RUNNING reading of the change"
            )
        else:
            evidence.extend(
                f"integration reading SEEN RUNNING: {r}" for r in ev.seen_running
            )
            unticked = [c for c in ev.criteria if c not in ev.criteria_ticked]
            if unticked:
                missing.append(
                    f"no dod_verify check ran{why}; the change reads SEEN RUNNING but "
                    f"{', '.join(unticked)} not ticked as met on the ticket"
                )

    missing.extend(ev.requirement_holds)
    evidence.extend(lab.answers)
    evidence.extend(second.answers)
    missing.extend(f"{h.label} is open: {h.detail}" for h in lab.holds)

    refusal: EnumCloserRefusal | None = None
    if not ev.checks:
        if ev.merged_prs:
            refusal = EnumCloserRefusal.MERGED_NOT_PROVEN_RUNNING
            evidence.extend(f"merged PR {pr} names the ticket" for pr in ev.merged_prs)
            missing.append(
                f"{MERGED_NOT_PROVEN_RUNNING}: {', '.join(ev.merged_prs)} names the ticket; a merged pull request "
                "finds the ticket and proves no criterion"
            )
        missing.append(
            "no dod_verify check ran, so no criterion's falsifier is answered; a SEEN RUNNING reading, a ticked "
            "box or a merged pull request is not that evidence"
        )

    if missing:
        return ModelEligibility(
            ticket_id=ev.ticket_id,
            verdict=EnumCloserVerdict.LEAVE,
            evidence=tuple(evidence),
            missing=tuple(missing),
            refusal=refusal,
            lab_answered=lab.answered,
            lab_holds=tuple(
                sorted(
                    (*lab.holds, *second.holds),
                    key=lambda h: ev.criteria.index(h.label),
                )
            ),
        )
    return ModelEligibility(
        ticket_id=ev.ticket_id,
        verdict=EnumCloserVerdict.CLOSE,
        basis="checks",
        evidence=tuple(evidence),
        lab_answered=lab.answered,
    )


def _with_hold(reason: str, label: str, second: LabJudgment) -> str:
    """``reason``, and why no second reading answers the requirement when a source of readings says so."""
    for hold in second.holds:
        if hold.label == label and hold.reason is not EnumLabReadingHold.NO_SOURCE:
            return f"{reason}; {hold.detail}"
    return reason


def _falsifiers(
    ev: ModelTicketEvidence, bound: dict[str, list[str]], second: LabJudgment
) -> tuple[list[str], list[str]]:
    """For each bound criterion: the checks that answer its falsifier, or why it stays open."""
    typed = {f.label: f for f in ev.falsifiers}
    answered: list[str] = []
    unanswered: list[str] = []
    for label in ev.criteria:
        falsifier = typed.get(label)
        if label not in bound or (
            falsifier is not None and falsifier.kind is EnumFalsifierKind.LAB_READING
        ):
            continue
        if label in second.answered:
            continue
        if falsifier is None or falsifier.kind is not EnumFalsifierKind.TEST_RUN:
            reason = (
                falsifier.reason if falsifier else "its falsifier was not read"
            ) or "its falsifier is not a test run"
            unanswered.append(
                _with_hold(
                    f"{label} is open: the closer cannot tell that any bound check answers its falsifier: {reason}",
                    label,
                    second,
                )
            )
            continue
        ids = answering_checks(falsifier, ev.checks)
        if ids is None:
            where = f" in {falsifier.repository}" if falsifier.repository else ""
            unanswered.append(
                _with_hold(
                    f"{label} is open: no passing behaviour check bound to it ran "
                    f"{describe_targets(falsifier.targets)}{where}, which its falsifier names",
                    label,
                    second,
                )
            )
            continue
        answered.append(f"{label} falsifier answered by {', '.join(ids)}")
    return answered, unanswered


class HandlerSprintCloserEligibility:
    """Node handler over :func:`decide_eligibility`."""

    def handle(self, request: ModelTicketEvidence) -> ModelEligibility:
        return decide_eligibility(request)
