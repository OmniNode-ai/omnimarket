# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab work receipt of a placed proof, read back as that head's result.

Every receipt of the pool passes here; only those of the proof lane whose unit
id names a pull request and the receipt's own commit are answered.
"""

from __future__ import annotations

import re
from uuid import NAMESPACE_URL, uuid4, uuid5

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput

from omnimarket.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
)
from omnimarket.models.pr_landing_lab_proof import (
    PROOF_LANE,
    WORK_UNIT_PREFIX,
    EnumPrLandingLabProofOutcome,
    ModelPrLandingLabProofResult,
)

_UNIT_ID = re.compile(
    rf"^{WORK_UNIT_PREFIX}-(?P<pr>[1-9][0-9]*)-(?P<head>[0-9a-f]{{40}})$"
)


class HandlerPrLandingLabProofReceipt:
    """Maps one receipt to the result the pull request's row folds."""

    def handle(
        self, request: ModelLabWorkUnitReceipt
    ) -> ModelPrLandingLabProofResult | None:
        unit = _UNIT_ID.match(request.work_unit_id)
        if (
            request.lane != PROOF_LANE
            or unit is None
            or unit["head"] != request.commit_sha
        ):
            return None
        if request.status is not EnumLabWorkUnitStatus.COMPLETED:
            outcome = EnumPrLandingLabProofOutcome.NOT_RUN
        elif request.exit_code == 0:
            outcome = EnumPrLandingLabProofOutcome.PASSED
        else:
            outcome = EnumPrLandingLabProofOutcome.FAILED
        return ModelPrLandingLabProofResult(
            correlation_id=uuid5(NAMESPACE_URL, request.work_unit_id),
            repository=request.repo,
            pr_number=int(unit["pr"]),
            head_sha=request.commit_sha,
            outcome=outcome,
            host=request.host,
            log_path=request.log_path,
            detail=request.detail
            or f"status={request.status.value} exit={request.exit_code}",
        )

    async def handle_async(
        self, request: ModelLabWorkUnitReceipt
    ) -> ModelHandlerOutput[None]:
        result = self.handle(request)
        return ModelHandlerOutput.for_effect(
            input_envelope_id=uuid4(),
            correlation_id=result.correlation_id if result else uuid4(),
            handler_id="node_pr_landing_lab_prover_effect.proof_receipt",
            events=() if result is None else (result,),
        )


__all__: list[str] = ["HandlerPrLandingLabProofReceipt"]
