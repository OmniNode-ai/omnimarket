# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Validate the on-demand input and partial-read boundary with the shared types."""

from datetime import UTC, datetime
from uuid import UUID

import pytest
from pydantic import ValidationError

from omnimarket.models.rsd_delivery.model_evidence_reading import (
    ModelSourceReading,
    ReadingState,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_rsd_delivery_evidence_request import (
    ModelRsdDeliveryEvidenceRequest,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_rsd_delivery_evidence_result import (
    EnumEvidenceRefusal,
    ModelEvidenceSource,
    ModelRsdDeliveryEvidenceResult,
)

pytestmark = pytest.mark.unit


def test_request_cannot_supply_a_verdict_or_a_truth_value_as_a_number() -> None:
    request = ModelRsdDeliveryEvidenceRequest(
        repo="example/project", number=2, correlation_id=UUID(int=46)
    )
    assert request == ModelRsdDeliveryEvidenceRequest.model_validate_json(
        request.model_dump_json()
    )
    for change in ({"number": True}, {"repo": "project"}, {"passed": True}):
        with pytest.raises(ValidationError):
            ModelRsdDeliveryEvidenceRequest.model_validate(
                {**request.model_dump(), **change}
            )


def test_unavailable_rollup_preserves_its_error_without_making_up_counts() -> None:
    read = ModelSourceReading(
        state=ReadingState.not_read,
        read_at=datetime(2026, 12, 31, tzinfo=UTC),
        stale=False,
        error="TimeoutError",
        value=None,
    )
    source = ModelEvidenceSource(name="ci_checks", reading=read)
    result = ModelRsdDeliveryEvidenceResult(
        repo="example/project",
        number=2,
        correlation_id=UUID(int=46),
        sources=(source,),
        record=None,
        refusal=EnumEvidenceRefusal.ROLLUP_UNREAD,
    )
    assert (
        ModelRsdDeliveryEvidenceResult.model_validate_json(result.model_dump_json())
        == result
    )
    for change in ({"refusal": None}, {"sources": ()}, {"sources": (source, source)}):
        with pytest.raises(ValidationError):
            ModelRsdDeliveryEvidenceResult.model_validate(
                {**result.model_dump(), **change}
            )
