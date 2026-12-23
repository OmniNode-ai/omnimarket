# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Project the real store's task and local form link into the two tool replies."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

import omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry as entry
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormAddress,
)
from omnimarket.nodes.node_agent_performance_review_finish_orchestrator.models.model_agent_performance_review_finish import (
    ModelAgentPerformanceReviewFinishResult,
)
from omnimarket.nodes.node_agent_performance_review_start_orchestrator.models.model_agent_performance_review_start import (
    ModelAgentPerformanceReviewStartResult,
)
from tests.agent_performance_review.fixtures import finish_body, start_body
from tests.nodes.node_agent_performance_review_form_effect.local_store_fixture import (
    LocalSQLiteStore,
)

pytestmark = pytest.mark.unit


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)


def _review_token(store: LocalSQLiteStore, task_id: str) -> SecretStr:
    reply = store.handle(
        entry.ModelAgentPerformanceReviewStoreRequest(
            body=entry.ModelAgentPerformanceReviewStoreReviewTokenRequest(
                task_id=task_id
            )
        )
    ).body
    assert isinstance(reply, entry.ModelAgentPerformanceReviewStoreReviewTokenResult)
    return reply.token


@pytest.mark.parametrize(
    ("baseline_missing", "interrupted", "status"),
    [(False, True, "interrupted"), (True, False, "awaiting_review")],
)
def test_start_and_finish_use_the_same_stored_link_on_retry(
    tmp_path: Path, baseline_missing: bool, interrupted: bool, status: str
) -> None:
    clock = FixedClock()
    store = LocalSQLiteStore(tmp_path, clock=clock)
    address = ModelAgentPerformanceReviewFormAddress(
        base_url="http://127.0.0.1:8111", review_path_prefix="/team/reviews/"
    )
    start_request = entry.ModelAgentPerformanceReviewStoreRequest.model_validate(
        {
            "body": {
                "operation": "start_task",
                "now": clock.now(),
                "request": {**start_body(), "baseline_missing": baseline_missing},
            }
        }
    )
    started = store.handle(start_request).body
    assert isinstance(started, entry.ModelAgentPerformanceReviewStoreStartTaskResult)
    task_id = started.task.task_id
    token = _review_token(store, task_id)
    first = ModelAgentPerformanceReviewStartResult.from_task(
        started.task, address=address, token=token
    )
    assert first.model_dump(mode="json") == {
        "task_id": task_id,
        "revision": 1,
        "review_url": f"{address.base_url}/team/reviews/{token.get_secret_value()}/",
    }

    finish_request = entry.ModelAgentPerformanceReviewStoreRequest.model_validate(
        {
            "body": {
                "operation": "finish_task",
                "now": clock.now(),
                "request": {
                    **finish_body(),
                    "task_id": task_id,
                    "interrupted": interrupted,
                },
            }
        }
    )
    for _ in range(2):
        finished = store.handle(finish_request).body
        assert isinstance(
            finished, entry.ModelAgentPerformanceReviewStoreFinishTaskResult
        )
        assert finished.task.baseline_missing is baseline_missing
        final = ModelAgentPerformanceReviewFinishResult.from_task(
            finished.task, address=address, token=_review_token(store, task_id)
        )
        assert final.model_dump(mode="json") == {
            "task_id": task_id,
            "status": status,
            "revision": 2,
            "review_url": first.review_url,
            "review": None,
            "delegation_correlation_id": None,
            "delegation_receipt": None,
        }
    replayed = store.handle(start_request).body
    assert isinstance(replayed, entry.ModelAgentPerformanceReviewStoreStartTaskResult)
    after_finish = ModelAgentPerformanceReviewStartResult.from_task(
        replayed.task, address=address, token=_review_token(store, task_id)
    )
    assert after_finish.review_url == first.review_url
    assert after_finish.revision == 2


def test_finish_result_has_a_closed_frozen_schema() -> None:
    fields = {
        "task_id": "task-1",
        "status": "awaiting_review",
        "review_url": "http://127.0.0.1:8111/r/example/",
        "revision": 2,
    }
    result = ModelAgentPerformanceReviewFinishResult.model_validate(fields)
    schema = result.model_json_schema()
    assert set(schema["required"]) == set(fields)
    assert schema["additionalProperties"] is False
    with pytest.raises(ValidationError, match="frozen"):
        result.revision = 3
    for invalid in (
        {"status": "done"},
        {"task_url": "example"},
        {"review_url": 3},
        {"revision": 0},
        {"revision": "2"},
        {"task_id": ""},
    ):
        with pytest.raises(ValidationError):
            ModelAgentPerformanceReviewFinishResult.model_validate(fields | invalid)
