# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one eligibility rule of the sprint closer. Every caller (the one-time triage and the workflow) calls this.

A ticket may close on one of two bases, and on nothing else:

* checks: dod_verify ran the ticket's contract, no check of the run failed or was left unrun, and every acceptance
  criterion the ticket labels is met. A criterion is met only by evidence of the kind its own falsifier asks for
  (``sprint_closer_falsifier``): a passing behaviour check bound to it that ran every test the falsifier names. A
  falsifier that is not a test run, and a criterion with no falsifier, leave the criterion open, because the closer
  cannot tell that any bound check answers it;
* merged_pr: checks are absent, a merged pull request names the ticket, and ``closer_by_pr_rules.decide`` finds no
  exception (an epic, an open pull request naming the ticket). RULING 2026-12-08T22:26:58Z: this basis does not read
  the criteria.

A SEEN RUNNING reading of the change and a ticked box are reported and meet no criterion. ``missing`` names each reason
a ticket is left.
"""

from __future__ import annotations

from temporalio import workflow

# The package __init__ imports this module inside the Temporal workflow sandbox; the by-PR rules' package reads paths.
with workflow.unsafe.imports_passed_through():
    from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_by_pr_rules import (
        DECISION_CLOSE,
        TicketFacts,
        decide,
    )

from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    answering_checks,
    describe_targets,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCheckStatus,
    EnumCloserVerdict,
    EnumFalsifierKind,
    ModelEligibility,
    ModelTicketEvidence,
)


def decide_eligibility(ev: ModelTicketEvidence) -> ModelEligibility:
    missing: list[str] = []
    evidence: list[str] = []
    if not ev.criteria:
        missing.append(
            "the ticket labels no acceptance criterion (AC<n>), so nothing can be checked"
        )

    if ev.checks:
        bound: dict[str, list[str]] = {}
        for check in ev.checks:
            for label in check.binds:
                bound.setdefault(label, []).append(check.evidence_id)
            if check.status is EnumCheckStatus.PASS:
                where = f" from {ev.contract_ref}" if ev.contract_ref else ""
                binds = f" (binds {', '.join(check.binds)})" if check.binds else ""
                evidence.append(
                    f"dod_verify check {check.evidence_id} passed{binds}{where}"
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
            if label not in bound:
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

    if not ev.checks:
        missing.append(
            "no dod_verify check ran, so no criterion's falsifier is answered; a SEEN RUNNING reading or a ticked "
            "box is not that evidence"
        )
        if ev.merged_prs is not None:
            by_pr = _decide_by_pr(ev)
            if by_pr is not None:
                return by_pr
            missing.append(_by_pr_reason(ev))

    if missing:
        return ModelEligibility(
            ticket_id=ev.ticket_id,
            verdict=EnumCloserVerdict.LEAVE,
            evidence=tuple(evidence),
            missing=tuple(missing),
        )
    return ModelEligibility(
        ticket_id=ev.ticket_id,
        verdict=EnumCloserVerdict.CLOSE,
        basis="checks",
        evidence=tuple(evidence),
    )


def _falsifiers(
    ev: ModelTicketEvidence, bound: dict[str, list[str]]
) -> tuple[list[str], list[str]]:
    """For each bound criterion: the checks that answer its falsifier, or why it stays open."""
    typed = {f.label: f for f in ev.falsifiers}
    answered: list[str] = []
    unanswered: list[str] = []
    for label in ev.criteria:
        if label not in bound:
            continue
        falsifier = typed.get(label)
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
            unanswered.append(
                f"{label} is open: no passing behaviour check bound to it ran "
                f"{describe_targets(falsifier.targets)}{where}, which its falsifier names"
            )
            continue
        answered.append(f"{label} falsifier answered by {', '.join(ids)}")
    return answered, unanswered


def _by_pr_facts(ev: ModelTicketEvidence) -> TicketFacts:
    return TicketFacts(state="", child_count=ev.child_count or 0, issue_class="")


def _decide_by_pr(ev: ModelTicketEvidence) -> ModelEligibility | None:
    """CLOSE on a merged PR naming the ticket, by ``closer_by_pr_rules.decide``; None when it keeps the ticket open."""
    if ev.child_count is None:
        return None
    ticket = ev.ticket_id
    verdict = decide(
        ticket,
        {ticket: ev.merged_prs or ()},
        {ticket: ev.open_prs},
        _by_pr_facts(ev),
    )
    if verdict.decision != DECISION_CLOSE:
        return None
    return ModelEligibility(
        ticket_id=ticket,
        verdict=EnumCloserVerdict.CLOSE,
        basis="merged_pr",
        evidence=tuple(f"merged PR {pr} names the ticket" for pr in verdict.merged),
    )


def _by_pr_reason(ev: ModelTicketEvidence) -> str:
    if ev.child_count is None:
        return "merged-pr basis: child ticket count not read, so an epic cannot be ruled out"
    ticket = ev.ticket_id
    verdict = decide(
        ticket,
        {ticket: ev.merged_prs or ()},
        {ticket: ev.open_prs},
        _by_pr_facts(ev),
    )
    return f"merged-pr basis: {verdict.exception}"


class HandlerSprintCloserEligibility:
    """Node handler over :func:`decide_eligibility`."""

    def handle(self, request: ModelTicketEvidence) -> ModelEligibility:
        return decide_eligibility(request)
