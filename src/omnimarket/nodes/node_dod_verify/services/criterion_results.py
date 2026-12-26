# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One result per declared acceptance criterion of a verification run (OMN-28271).

A criterion is verified only by a passing behaviour check with an accepted
binding to it, and never when a bound check failed. A criterion that no check
answers is reported as unproven, never left out.
"""

from __future__ import annotations

from collections.abc import Sequence

from omnimarket.enums.enum_check_proof_class import EnumCheckProofClass
from omnimarket.enums.enum_dod_criterion_verdict import EnumDodCriterionVerdict
from omnimarket.models.model_dod_criterion_result import ModelDodCriterionResult
from omnimarket.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    ModelEvidenceCheckResult,
)


def _label(raw: str) -> str:
    return raw.strip().upper().replace("-", "").replace("_", "")


def resolve_criterion_results(
    declared_criteria: Sequence[str],
    checks: Sequence[ModelEvidenceCheckResult],
    *,
    drift_refused: bool,
) -> tuple[ModelDodCriterionResult, ...]:
    """One result per declared criterion, in declaration order.

    ``drift_refused`` says the ticket's criteria are no longer the ones the
    contract was accepted against, so no passing check can verify one.
    """
    results: list[ModelDodCriterionResult] = []
    for label in dict.fromkeys(_label(raw) for raw in declared_criteria):
        if not label:
            continue
        bound = [
            check
            for check in checks
            if label in {_label(x) for x in check.binds_ac}
            and label not in {_label(x) for x in check.draft_binds_ac}
        ]
        failed = [c for c in bound if c.status is EnumEvidenceCheckStatus.FAILED]
        passed = [
            c
            for c in bound
            if c.status is EnumEvidenceCheckStatus.VERIFIED
            and c.proof_class is EnumCheckProofClass.BEHAVIOR
        ]
        deciding: ModelEvidenceCheckResult | None
        if failed:
            verdict, deciding = EnumDodCriterionVerdict.FAILED, failed[0]
        elif passed and not drift_refused:
            verdict, deciding = EnumDodCriterionVerdict.VERIFIED, passed[0]
        else:
            verdict = EnumDodCriterionVerdict.UNPROVEN
            candidates = passed or bound
            deciding = candidates[0] if candidates else None
        results.append(
            ModelDodCriterionResult(
                criterion_label=label,
                verdict=verdict,
                evidence_id=None if deciding is None else deciding.evidence_id,
            )
        )
    return tuple(results)


__all__ = ["resolve_criterion_results"]
