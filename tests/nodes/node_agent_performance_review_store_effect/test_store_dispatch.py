# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exercise the native SQLite operations through their typed request and reply."""

import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry as entry
from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewStoreOverlay,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_records import (
    ModelAgentPerformanceReviewTask,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.handlers.handler_store import (
    HandlerAgentPerformanceReviewStore,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.handlers.sqlite_connection_adapter import (
    open_store,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store import (
    dispatch as store_dispatch,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store import (
    tasks as store_tasks,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.dispatch import (
    dispatch_store_request,
)
from tests.agent_performance_review.fixtures import (
    finish_body,
    rating_rows,
    start_body,
    submission_body,
)

pytestmark = pytest.mark.unit
MIGRATED_AT = datetime(2026, 1, 1, tzinfo=UTC)
EVENT_TIME = MIGRATED_AT + timedelta(days=1)


class FixedClock:
    def now(self) -> datetime:
        return MIGRATED_AT


def test_closed_handler_rejects_calls_without_destroying_store(tmp_path: Path) -> None:
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path, sqlite_busy_timeout_ms=1000
    )
    request = entry.ModelAgentPerformanceReviewStoreRequest.model_validate(
        {"body": {"operation": "open"}}
    )
    handler = HandlerAgentPerformanceReviewStore(overlay=overlay, clock=FixedClock())
    assert isinstance(
        handler.handle(request).body, entry.ModelAgentPerformanceReviewStoreOpenResult
    )
    handler.close()
    handler.close()
    with pytest.raises(RuntimeError, match="closed"):
        handler.handle(request)
    replacement = HandlerAgentPerformanceReviewStore(
        overlay=overlay, clock=FixedClock()
    )
    assert isinstance(
        replacement.handle(request).body,
        entry.ModelAgentPerformanceReviewStoreOpenResult,
    )
    replacement.close()


def _call(
    overlay: ModelAgentPerformanceReviewStoreOverlay,
    operation: str,
    **fields: object,
) -> entry.ModelAgentPerformanceReviewStoreResult:
    request = entry.ModelAgentPerformanceReviewStoreRequest.model_validate(
        {"body": {"operation": operation, **fields}}
    )
    return dispatch_store_request(request, overlay=overlay, clock=FixedClock())


def test_dispatches_the_review_workflow_across_separate_connections(
    tmp_path: Path,
) -> None:
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path, sqlite_busy_timeout_ms=1000
    )
    opened = _call(overlay, "open").body
    assert isinstance(opened, entry.ModelAgentPerformanceReviewStoreOpenResult)
    assert opened.schema_version == 5

    started = _call(overlay, "start_task", now=EVENT_TIME, request=start_body()).body
    assert isinstance(started, entry.ModelAgentPerformanceReviewStoreStartTaskResult)
    assert started.task.created_at == EVENT_TIME
    task_id = started.task.task_id
    finished = _call(
        overlay,
        "finish_task",
        now=EVENT_TIME,
        request={**finish_body(), "task_id": task_id},
    ).body
    assert isinstance(finished, entry.ModelAgentPerformanceReviewStoreFinishTaskResult)
    assert finished.task.status == "awaiting_review"
    found = _call(overlay, "review_token", task_id=task_id).body
    assert isinstance(found, entry.ModelAgentPerformanceReviewStoreReviewTokenResult)
    token = found.token

    skipped = _call(
        overlay, "save_review", token=token, now=EVENT_TIME, submission={"skip": True}
    ).body
    assert isinstance(skipped, entry.ModelAgentPerformanceReviewStoreSaveReviewResult)
    assert skipped.task == finished.task
    pending = _call(overlay, "card", token=token).body
    assert isinstance(pending, entry.ModelAgentPerformanceReviewStoreCardResult)
    assert pending.card is not None
    assert pending.card.review is None
    approved = _call(
        overlay,
        "save_review",
        token=token,
        now=EVENT_TIME,
        submission={**submission_body(), "revision": pending.card.revision},
    ).body
    assert isinstance(approved, entry.ModelAgentPerformanceReviewStoreSaveReviewResult)
    assert approved.task.status == "reviewed"
    reopened = _call(overlay, "card", token=token).body
    assert isinstance(reopened, entry.ModelAgentPerformanceReviewStoreCardResult)
    assert reopened.card is not None
    assert reopened.card.review is not None
    assert reopened.card.review.recorded_at == EVENT_TIME
    assert reopened.card.review.ratings.model_dump() == rating_rows()

    with open_store(overlay, MIGRATED_AT.isoformat()) as db:
        assert [
            r[0]
            for r in db.execute("SELECT DISTINCT applied_at FROM schema_migrations")
        ] == [MIGRATED_AT.isoformat()]
        assert (
            db.execute("SELECT COUNT(*) FROM task_events WHERE kind='skip'").fetchone()[
                0
            ]
            == 1
        )


def test_dispatch_preserves_deadline_and_lookup_errors(tmp_path: Path) -> None:
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path / "cards", sqlite_busy_timeout_ms=1000
    )
    with pytest.raises(AgentPerformanceReviewError) as expired:
        _call(overlay, "open", deadline=time.monotonic() - 1)
    assert expired.value.error.code == "timeout"
    assert not overlay.data_dir.exists()
    with pytest.raises(AgentPerformanceReviewError) as missing:
        _call(overlay, "review_token", task_id="missing")
    assert missing.value.error.code == "task_not_found"


def test_writer_taking_lock_after_open_preserves_call_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path, sqlite_busy_timeout_ms=1000
    )
    with open_store(overlay, MIGRATED_AT.isoformat()) as holder:
        observed = time.monotonic()
        # SQLite accepts only whole milliseconds. Keep the setup and mutation
        # clock readings reproducibly inside the same fractional millisecond.
        deadline = observed + 0.0405
        with monkeypatch.context() as patch:
            patch.setattr(time, "monotonic", lambda: observed)
            patch.setattr(store_tasks, "monotonic", lambda: observed + 0.0001)

            def start_while_locked(
                db: sqlite3.Connection,
                request: entry.ModelAgentPerformanceReviewStoreStartTaskRequest,
            ) -> ModelAgentPerformanceReviewTask:
                holder.execute("BEGIN IMMEDIATE")
                return store_tasks.start_task(db, request)

            patch.setattr(store_dispatch, "start_task", start_while_locked)
            with pytest.raises(AgentPerformanceReviewError) as failure:
                _call(
                    overlay,
                    "start_task",
                    now=EVENT_TIME,
                    request=start_body(),
                    deadline=deadline,
                )
        assert failure.value.error.code == "timeout"
        assert holder.in_transaction
        holder.execute("ROLLBACK")
        assert holder.execute("SELECT COUNT(*) FROM task_records").fetchone()[0] == 0
    assert isinstance(
        _call(overlay, "start_task", now=EVENT_TIME, request=start_body()).body,
        entry.ModelAgentPerformanceReviewStoreStartTaskResult,
    )


def _export(
    overlay: ModelAgentPerformanceReviewStoreOverlay,
    limit: int,
    after: str | None = None,
) -> entry.ModelAgentPerformanceReviewStoreExportResult:
    result = _call(overlay, "export", after_task_id=after, limit=limit).body
    assert isinstance(result, entry.ModelAgentPerformanceReviewStoreExportResult)
    return result


def test_export_pages_saved_snapshots_and_skip_counts_without_writing_events(
    tmp_path: Path,
) -> None:
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path, sqlite_busy_timeout_ms=1000
    )
    empty = _export(overlay, 1)
    assert empty.lines == ()
    assert empty.next_after_task_id is None
    ids = {}
    for name in ("untouched", "finished", "skipped", "rated", "skipped-then-rated"):
        started = _call(
            overlay,
            "start_task",
            now=EVENT_TIME,
            request={**start_body(), "request_id": name},
        ).body
        assert isinstance(
            started, entry.ModelAgentPerformanceReviewStoreStartTaskResult
        )
        task_id = ids[name] = started.task.task_id
        if name == "untouched":
            continue
        finished = _call(
            overlay,
            "finish_task",
            now=EVENT_TIME,
            request={**finish_body(), "task_id": task_id},
        ).body
        assert isinstance(
            finished, entry.ModelAgentPerformanceReviewStoreFinishTaskResult
        )
        token = _call(overlay, "review_token", task_id=task_id).body
        assert isinstance(
            token, entry.ModelAgentPerformanceReviewStoreReviewTokenResult
        )
        if name in ("skipped", "skipped-then-rated"):
            for seconds in (1, 2):
                _call(
                    overlay,
                    "save_review",
                    now=EVENT_TIME + timedelta(seconds=seconds),
                    token=token.token,
                    submission={"skip": True},
                )
        if name in ("rated", "skipped-then-rated"):
            _call(
                overlay,
                "save_review",
                now=EVENT_TIME,
                token=token.token,
                submission={**submission_body(), "revision": finished.task.revision},
            )
            _call(
                overlay,
                "finish_task",
                now=EVENT_TIME,
                request={
                    "task_id": task_id,
                    "event_id": "later-finish",
                    "result": "Subsequent agent update",
                },
            )

    with open_store(overlay, MIGRATED_AT.isoformat()) as db:
        before = list(db.iterdump())
    eligible = sorted(ids[name] for name in ("skipped", "rated", "skipped-then-rated"))
    first = _export(overlay, 2)
    assert [line.task_id for line in first.lines] == eligible[:2]
    assert first.next_after_task_id == eligible[1]
    last = _export(overlay, 2, first.next_after_task_id)
    assert [line.task_id for line in last.lines] == eligible[2:]
    assert last.next_after_task_id is None
    exact = _export(overlay, 3)
    assert exact.lines == first.lines + last.lines
    assert exact.next_after_task_id is None
    past_end = _export(overlay, 1, eligible[-1])
    assert past_end.lines == ()
    assert past_end.next_after_task_id is None

    lines = {line.task_id: line for line in exact.lines}
    assert lines[ids["skipped"]].review is None
    assert lines[ids["skipped"]].skip_count == 2
    assert lines[ids["skipped-then-rated"]].skip_count == 2
    assert lines[ids["rated"]].skip_count == 0
    for name in ("rated", "skipped-then-rated"):
        line = lines[ids[name]]
        assert line.review is not None
        assert line.review.ratings.model_dump() == rating_rows()
        assert line.result == finish_body()["result"]
        assert line.revision == 2
    with open_store(overlay, MIGRATED_AT.isoformat()) as db:
        assert list(db.iterdump()) == before


def test_export_respects_expired_deadline_after_store_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store import (
        export,
    )

    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path, sqlite_busy_timeout_ms=1000
    )
    deadline = time.monotonic() + 10
    monkeypatch.setattr(export, "monotonic", lambda: deadline)
    with pytest.raises(AgentPerformanceReviewError) as failure:
        _call(overlay, "export", limit=1, deadline=deadline)
    assert failure.value.error.code == "timeout"
    assert _export(overlay, 1).lines == ()
