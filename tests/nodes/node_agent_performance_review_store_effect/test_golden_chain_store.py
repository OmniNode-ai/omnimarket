# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract-built native SQLite store: task, human review, reopen and export."""

from datetime import UTC, datetime

import pytest
from omnibase_infra.models.dispatch.model_system_clock import SYSTEM_CLOCK
from omnibase_spi.protocols.core.protocol_clock import ProtocolClock

import omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry as entry
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewStoreOverlay,
)
from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
    _builder,
    _node_contract,
    _resolve,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.handlers.handler_store import (
    HandlerAgentPerformanceReviewStore,
)
from tests.agent_performance_review.fixtures import (
    finish_body,
    start_body,
    submission_body,
)

pytestmark = pytest.mark.unit


def test_store_review_survives_reopen_and_exports_without_token(tmp_path):
    contract = _node_contract("node_agent_performance_review_store_effect")
    bindings = _resolve(contract, {ProtocolClock: SYSTEM_CLOCK})
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path / "store", sqlite_busy_timeout_ms=3000
    )

    def new_store():
        handler = _builder(contract)(overlay=overlay, **bindings)
        assert isinstance(handler, HandlerAgentPerformanceReviewStore)
        return handler

    def call(store, operation, **fields):
        request = entry.ModelAgentPerformanceReviewStoreRequest.model_validate(
            {"body": {"operation": operation, **fields}}
        )
        return store.handle(request).body

    now = datetime(2026, 1, 1, tzinfo=UTC)
    store = new_store()
    opened = call(store, "open")
    assert isinstance(opened, entry.ModelAgentPerformanceReviewStoreOpenResult)
    started = call(store, "start_task", request=start_body(), now=now)
    assert isinstance(started, entry.ModelAgentPerformanceReviewStoreStartTaskResult)
    finished = call(
        store,
        "finish_task",
        request={**finish_body(), "task_id": started.task.task_id},
        now=now,
    )
    assert isinstance(finished, entry.ModelAgentPerformanceReviewStoreFinishTaskResult)
    token_result = call(store, "review_token", task_id=started.task.task_id)
    assert isinstance(
        token_result, entry.ModelAgentPerformanceReviewStoreReviewTokenResult
    )
    token = token_result.token
    card = call(store, "card", token=token)
    assert isinstance(card, entry.ModelAgentPerformanceReviewStoreCardResult)
    assert card.card is not None
    assert card.card.status == "awaiting_review"
    review = {**submission_body(), "revision": card.card.revision}
    saved = call(store, "save_review", token=token, submission=review, now=now)
    assert isinstance(saved, entry.ModelAgentPerformanceReviewStoreSaveReviewResult)
    assert saved.task.status == "reviewed"
    store.close()

    reopened = new_store()
    try:
        restored_token = call(reopened, "review_token", task_id=started.task.task_id)
        assert isinstance(
            restored_token, entry.ModelAgentPerformanceReviewStoreReviewTokenResult
        )
        assert restored_token.token == token
        restored = call(reopened, "card", token=token)
        assert isinstance(restored, entry.ModelAgentPerformanceReviewStoreCardResult)
        assert restored.card is not None
        assert restored.card.review is not None
        assert restored.card.review.ratings.model_dump() == review["ratings"]
        exported = call(reopened, "export", limit=10)
        assert isinstance(exported, entry.ModelAgentPerformanceReviewStoreExportResult)
        assert len(exported.lines) == 1
        assert exported.lines[0].task_id == started.task.task_id
        assert token.get_secret_value() not in exported.model_dump_json()
    finally:
        reopened.close()
