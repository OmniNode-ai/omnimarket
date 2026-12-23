# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one eligibility rule of the sprint closer. Every caller (the one-time triage and the workflow) calls this.

A ticket may close on one basis only: dod_verify ran the ticket's contract, no check of the run failed or was left
unrun, and every acceptance criterion the ticket labels is met. A criterion is met only by a passing behaviour check
bound to it that runs every test its falsifier names (``falsifier_tests``); any other falsifier leaves it open. A SEEN
RUNNING reading or a merged pull request naming the ticket is reported beside the open criterion and meets nothing.

``missing`` names each reason a ticket is left.
"""

from __future__ import annotations

from omnimarket.nodes.node_sprint_closer_effect.handlers.falsifier_tests import (
    open_reason,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCheckStatus,
    EnumCloserVerdict,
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
            reason = open_reason(label, ev.falsifiers, ev.checks)
            if reason:
                missing.append(reason)
    else:
        why = f" ({ev.contract_error})" if ev.contract_error else ""
        missing.append(f"no dod_verify check ran{why}")
        if ev.seen_running_error:
            missing.append(
                f"the integration ledger could not be read ({ev.seen_running_error})"
            )
        evidence.extend(
            f"integration reading SEEN RUNNING: {r}" for r in ev.seen_running
        )
        evidence.extend(
            f"merged PR {pr} names the ticket" for pr in ev.merged_prs or ()
        )
        alone = [
            name
            for name, held in (
                ("a SEEN RUNNING reading", ev.seen_running),
                ("a merged pull request", ev.merged_prs),
            )
            if held
        ]
        for label in ev.criteria:
            missing.append(
                f"{label} is open: {' and '.join(alone)} alone does not meet a criterion"
                if alone
                else f"{label} is open: no check run answers its falsifier"
            )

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


class HandlerSprintCloserEligibility:
    """Node handler over :func:`decide_eligibility`."""

    def handle(self, request: ModelTicketEvidence) -> ModelEligibility:
        return decide_eligibility(request)
