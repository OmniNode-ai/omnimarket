# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One head's proof request, placed as a lab work unit.

The unit goes to ``node_lab_work_unit_effect`` over its command topic, at the
exact head. Which pool host runs it and what command proves a head are a
deployment's to declare, in the settings store's record for this node; the
default declares neither. With no declaration nothing is placed, and the request is
answered as not run, so the pull request's row hands it over as work instead of
waiting.

The unit id carries the pull request and the head, so the receipt's side needs
no stored state.
"""

from __future__ import annotations

from uuid import uuid4

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.model_lab_work_unit import ModelLabWorkUnitRequest
from omnimarket.models.pr_landing_lab_proof import (
    PROOF_LANE,
    WORK_UNIT_PREFIX,
    EnumPrLandingLabProofOutcome,
    ModelPrLandingLabProofPlacementOverlay,
    ModelPrLandingLabProofRequested,
    ModelPrLandingLabProofResult,
)


class HandlerPrLandingLabProofPlacement:
    """Turns a proof request into the lab work unit that runs it."""

    def __init__(
        self, *, overlay: ModelPrLandingLabProofPlacementOverlay | None = None
    ) -> None:
        self._overlay = overlay

    def handle(
        self, request: ModelPrLandingLabProofRequested
    ) -> ModelLabWorkUnitRequest | ModelPrLandingLabProofResult:
        overlay = load_store_setting(
            "node_pr_landing_lab_prover_effect",
            ModelPrLandingLabProofPlacementOverlay,
            explicit=self._overlay,
            default=ModelPrLandingLabProofPlacementOverlay(),
        )
        if not overlay.target_host or not overlay.argv:
            return ModelPrLandingLabProofResult(
                correlation_id=request.correlation_id,
                repository=request.repository,
                pr_number=request.pr_number,
                head_sha=request.head_sha,
                outcome=EnumPrLandingLabProofOutcome.NOT_RUN,
                detail="no lab proof placement is declared",
            )
        return ModelLabWorkUnitRequest(
            work_unit_id=f"{WORK_UNIT_PREFIX}-{request.pr_number}-{request.head_sha}",
            target_host=overlay.target_host,
            repo=request.repository,
            commit_sha=request.head_sha,
            argv=list(overlay.argv),
            kind="test",
            lane=PROOF_LANE,
        )

    async def handle_async(
        self, request: ModelPrLandingLabProofRequested
    ) -> ModelHandlerOutput[None]:
        return ModelHandlerOutput.for_effect(
            input_envelope_id=uuid4(),
            correlation_id=request.correlation_id,
            handler_id="node_pr_landing_lab_prover_effect.proof_placement",
            events=(self.handle(request),),
        )


__all__: list[str] = ["HandlerPrLandingLabProofPlacement"]
