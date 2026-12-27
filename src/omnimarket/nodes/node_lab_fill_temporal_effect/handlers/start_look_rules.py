# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one question the start look adds to the early check: how the claimed labels differ (OMN-28621)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_start_look import (
    ModelStartLookFinding,
    ModelStartLookInput,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.early_rules import (
    judge_sets,
)


def _convert(findings: Sequence[Any]) -> tuple[ModelStartLookFinding, ...]:
    """The early check's findings as the row holds them."""
    return tuple(
        ModelStartLookFinding(
            question="difference",
            verdict=found.verdict.value,
            labels=found.labels,
            reason=found.reason,
        )
        for found in findings
    )


def judge_difference(
    request: ModelStartLookInput,
) -> tuple[ModelStartLookFinding, ...]:
    reference: tuple[str, ...] | None = None
    if request.contract_labels is not None:
        reference = request.contract_labels
    elif not request.continued:
        reference = request.original_order
    if reference is None or request.claimed_labels is None:
        return (
            ModelStartLookFinding(
                question="difference",
                verdict="not_judged",
                labels=(),
                reason="no reference or no claimed labels to judge against",
            ),
        )
    claimed = request.claimed_labels
    common = tuple(label for label in claimed if label in reference)
    extras = tuple(label for label in claimed if label not in reference)
    missing = tuple(label for label in reference if label not in claimed)
    appended = request.pending_additions or ()
    if not extras and not missing:
        return _convert(judge_sets(claimed, reference, appended, None))
    findings: list[ModelStartLookFinding] = []
    if extras:
        findings.extend(_convert(judge_sets(claimed, common, appended, None)))
    if missing and (not request.repair_declared or not common):
        findings.extend(_convert(judge_sets(common, reference, (), None)))
    elif missing:
        acceptances = request.acceptances or ()
        unproven: list[str] = []
        for label in missing:
            proven = any(
                acc.label == label
                and acc.accepted_by != request.lane
                and (
                    (
                        request.continued_head is not None
                        and acc.accepted_head == request.continued_head
                    )
                    or acc.covered_changed_since is False
                )
                for acc in acceptances
            )
            if not proven:
                unproven.append(label)
        if not unproven:
            findings.extend(
                _convert(
                    judge_sets(
                        common, reference, (), "repair with a current acceptance"
                    )
                )
            )
        else:
            findings.append(
                ModelStartLookFinding(
                    question="difference",
                    verdict="not_judged",
                    labels=tuple(unproven),
                    reason="acceptance is not proven for the missing labels",
                )
            )
    return tuple(findings)
