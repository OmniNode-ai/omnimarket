# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One proof request to the lab work unit, its receipt and the row's message."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from omnimarket.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.models.pr_landing_lab_proof import (
    ModelPrLandingLabProofPlacementOverlay,
    ModelPrLandingLabProofRequested,
)
from omnimarket.nodes.node_pr_landing_lab_prover_effect.handlers.handler_pr_landing_lab_proof_placement import (
    HandlerPrLandingLabProofPlacement,
)
from omnimarket.nodes.node_pr_landing_lab_prover_effect.handlers.handler_pr_landing_lab_proof_receipt import (
    HandlerPrLandingLabProofReceipt,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingLabProofResultIngress,
)

pytestmark = pytest.mark.unit


async def test_golden_chain_request_to_the_rows_result() -> None:
    request = ModelPrLandingLabProofRequested(
        correlation_id=uuid4(),
        repository="OmniNode-ai/omnimarket",
        pr_number=7,
        head_sha="c" * 40,
        requested_at=datetime(2026, 9, 27, tzinfo=UTC),
    )
    placement = HandlerPrLandingLabProofPlacement(
        overlay=ModelPrLandingLabProofPlacementOverlay(
            target_host="lab-1", argv=("uv", "run", "pytest")
        )
    )
    (unit,) = (await placement.handle_async(request)).events
    assert isinstance(unit, ModelLabWorkUnitRequest)
    receipt = ModelLabWorkUnitReceipt(
        work_unit_id=unit.work_unit_id,
        target_host=unit.target_host,
        host="lab-1",
        repo=unit.repo,
        commit_sha=unit.commit_sha,
        lane=unit.lane,
        status=EnumLabWorkUnitStatus.COMPLETED,
        exit_code=0,
    )
    (result,) = (await HandlerPrLandingLabProofReceipt().handle_async(receipt)).events
    message = ModelPrLandingLabProofResultIngress.model_validate(
        result.model_dump(mode="json")
    )
    assert message.landing_key == "OmniNode-ai/omnimarket#7"
    assert message.head_sha == request.head_sha
