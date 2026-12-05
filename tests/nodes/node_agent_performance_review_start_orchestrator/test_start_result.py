# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The start tool's reply contains only the fields a caller receives."""

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_agent_performance_review_start_orchestrator.models.model_agent_performance_review_start import (
    ModelAgentPerformanceReviewStartResult,
)

pytestmark = pytest.mark.unit


def test_start_result_has_a_closed_frozen_schema() -> None:
    fields = {
        "task_id": "task-1",
        "review_url": "http://127.0.0.1:8111/r/example/",
        "revision": 1,
    }
    result = ModelAgentPerformanceReviewStartResult.model_validate(fields)
    assert result.model_dump(mode="json") == fields
    schema = result.model_json_schema()
    assert set(schema["required"]) == set(fields)
    assert schema["additionalProperties"] is False
    with pytest.raises(ValidationError, match="frozen"):
        result.revision = 2
    for invalid in (
        {"token": "example"},
        {"status": "in_progress"},
        {"task_id": ""},
        {"revision": True},
        {"revision": 0},
        {"review_url": ""},
    ):
        with pytest.raises(ValidationError):
            ModelAgentPerformanceReviewStartResult.model_validate(fields | invalid)
