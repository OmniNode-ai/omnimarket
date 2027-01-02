# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one eligibility rule of the sprint closer. Every caller (the one-time triage and the workflow) calls this.

A ticket may close on one basis only: dod_verify ran the ticket's contract, no check of the run failed or was left
unrun, and every criterion the ticket labels is bound by a passing behaviour check that answers its falsifier
(``sprint_closer_falsifier``). A merged pull request naming the ticket finds the ticket and proves no criterion: it
is listed as evidence and the ticket is left with the refusal ``MERGED_NOT_PROVEN_RUNNING``, as the shared Done gate
refuses a merge with no runtime proof (OMN-22334). A SEEN RUNNING reading or a ticked box meets nothing either.

A requirement that begins "integrated:" is the exception (OMN-28327): no check answers it and it needs none bound;
only a lab reading does (``sprint_closer_lab_reading``).

``missing`` names each reason a ticket is left.
"""

from __future__ import annotations

from collections.abc import Sequence

from temporalio import workflow

# The package __init__ imports this module inside the Temporal workflow sandbox; the proof rules module runs git.
with workflow.unsafe.imports_passed_through():
    from omnimarket.handlers.runtime_proof_close_rules import MERGED_NOT_PROVEN_RUNNING

from omnimarket.models.criterion_reading.model_recorded_check_run import (
    EnumRecordedRunReason,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    IGNORED_SETTINGS,
    differing_options,
    read_prefix,
    run_segments,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
    judge_lab_readings,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_prefix import (
    compare,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_prefix import (
    EnumComparison,
    ModelPrefix,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCheckStatus,
    EnumCloserRefusal,
    EnumCloserVerdict,
    EnumFalsifierKind,
    ModelCheckResult,
    ModelCriterionFalsifier,
    ModelEligibility,
    ModelTestTarget,
    ModelTicketEvidence,
)

BEHAVIOR_PROOF_CLASS = "behavior"


def _with_recorded_runs(ev: ModelTicketEvidence) -> ModelTicketEvidence:
    """A lab check passes when every label of it has a recorded run that answers, and is otherwise unrun.

    Its detail is then the reason of each label that has none, so it is never reported as failed or passed.
    """
    checks = []
    for check in ev.checks:
        if not check.lab_commands:
            checks.append(check)
            continue
        labels = check.lab_labels
        found = {
            a.label: a for a in ev.recorded_runs if a.evidence_id == check.evidence_id
        }
        reasons = dict.fromkeys(
            found[label].detail if label in found else "no recorded result"
            for label in labels
            if label not in found
            or found[label].reason is not EnumRecordedRunReason.ANSWERED
        )
        checks.append(
            check.model_copy(
                update={"status": EnumCheckStatus.NOT_RUN, "detail": "; ".join(reasons)}
                if reasons
                else {
                    "status": EnumCheckStatus.PASS,
                    "detail": "",
                    "test_commands": check.lab_commands,
                }
            )
        )
    return ev.model_copy(update={"checks": tuple(checks)})


def decide_eligibility(ev: ModelTicketEvidence) -> ModelEligibility:
    ev = _with_recorded_runs(ev)
    missing: list[str] = []
    evidence: list[str] = []
    if not ev.criteria:
        missing.append(
            "the ticket labels no acceptance criterion (AC<n>), so nothing can be checked"
        )

    lab = judge_lab_readings(ev)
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
        answered, unanswered = _falsifiers(ev, bound)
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
            lab_holds=lab.holds,
        )
    return ModelEligibility(
        ticket_id=ev.ticket_id,
        verdict=EnumCloserVerdict.CLOSE,
        basis="checks",
        evidence=tuple(evidence),
        lab_answered=lab.answered,
    )


def _targets_run_as_asked(
    command: str, asked: ModelPrefix | None, options: Sequence[str]
) -> tuple[ModelTestTarget, ...]:
    return tuple(
        target
        for segment in run_segments(command)
        if segment.tests
        and compare(asked, segment.settings, IGNORED_SETTINGS) is EnumComparison.SAME
        and segment.options == tuple(options)
        for target in segment.targets
    )


def _covers(ran: ModelTestTarget, asked: ModelTestTarget) -> bool:
    return (
        (ran.path == asked.path or asked.path.startswith(f"{ran.path}/"))
        and ran.node in ("", asked.node)
        and ran.keyword in ("", asked.keyword)
        and ran.marker in ("", asked.marker)
    )


def _passing_bound_checks(
    falsifier: ModelCriterionFalsifier, checks: Sequence[ModelCheckResult]
) -> list[ModelCheckResult]:
    return [
        check
        for check in checks
        if check.status is EnumCheckStatus.PASS
        and check.proof_class == BEHAVIOR_PROOF_CLASS
        and falsifier.label in check.binds
        and (not falsifier.repository or falsifier.repository in check.repositories)
    ]


def answering_checks(
    falsifier: ModelCriterionFalsifier, checks: Sequence[ModelCheckResult]
) -> tuple[str, ...] | None:
    """The ids of the passing bound checks that answer the falsifier, or None when the closer cannot tell."""
    if falsifier.kind is not EnumFalsifierKind.TEST_RUN or not falsifier.targets:
        return None
    asked_settings = read_prefix(falsifier.settings, ran=False)
    ran = [
        (check.evidence_id, target)
        for check in _passing_bound_checks(falsifier, checks)
        for command in check.test_commands
        for target in _targets_run_as_asked(command, asked_settings, falsifier.options)
    ]
    ids: list[str] = []
    for asked in falsifier.targets:
        answer = next((i for i, target in ran if _covers(target, asked)), None)
        if answer is None:
            return None
        if answer not in ids:
            ids.append(answer)
    return tuple(ids)


def _other_options(
    falsifier: ModelCriterionFalsifier, checks: Sequence[ModelCheckResult]
) -> tuple[str, ...]:
    """The options that differ on a passing bound run of an asked test, so that a refusal can name them."""
    return tuple(
        sorted(
            {
                name
                for check in _passing_bound_checks(falsifier, checks)
                for command in check.test_commands
                for segment in run_segments(command)
                if any(
                    _covers(target, asked)
                    for target in segment.targets
                    for asked in falsifier.targets
                )
                for name in differing_options(falsifier.options, segment.options)
            }
        )
    )


def describe_targets(targets: Sequence[ModelTestTarget]) -> str:
    return ", ".join(
        t.path
        + (f"::{t.node}" if t.node else "")
        + (f" -k {t.keyword}" if t.keyword else "")
        + (f" -m {t.marker}" if t.marker else "")
        for t in targets
    )


def _falsifiers(
    ev: ModelTicketEvidence, bound: dict[str, list[str]]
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
        if falsifier is None or falsifier.kind is not EnumFalsifierKind.TEST_RUN:
            reason = (
                falsifier.reason if falsifier else "its falsifier was not read"
            ) or "its falsifier is not a test run"
            unanswered.append(
                f"{label} is open: the closer cannot tell that any bound check answers its falsifier: {reason}"
            )
            continue
        ids = answering_checks(falsifier, ev.checks)
        if ids is None:
            where = f" in {falsifier.repository}" if falsifier.repository else ""
            named = ", ".join(_other_options(falsifier, ev.checks))
            other = f"; a passing run had other options: {named}" if named else ""
            unanswered.append(
                f"{label} is open: no passing behaviour check bound to it ran "
                f"{describe_targets(falsifier.targets)}{where}, which its falsifier names{other}"
            )
            continue
        answered.append(f"{label} falsifier answered by {', '.join(ids)}")
    return answered, unanswered


class HandlerSprintCloserEligibility:
    """Node handler over :func:`decide_eligibility`."""

    def handle(self, request: ModelTicketEvidence) -> ModelEligibility:
        return decide_eligibility(request)
