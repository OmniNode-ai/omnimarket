# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Review or skip a finished task across separate local database sessions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest
from pydantic import SecretStr, ValidationError

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewStoreOverlay,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_review import (
    ModelAgentPerformanceReviewSkipRecord,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
    ModelAgentPerformanceReviewStoreFinishTaskRequest,
    ModelAgentPerformanceReviewStoreReviewTokenRequest,
    ModelAgentPerformanceReviewStoreSaveReviewRequest,
    ModelAgentPerformanceReviewStoreStartTaskRequest,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.handlers.sqlite_connection_adapter import (
    open_store,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.tasks import (
    card,
    finish_task,
    review_token,
    save_review,
    start_task,
)

pytestmark = pytest.mark.unit
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def _submission(
    token: SecretStr, revision: int, score: int = 4
) -> ModelAgentPerformanceReviewStoreSaveReviewRequest:
    return ModelAgentPerformanceReviewStoreSaveReviewRequest.model_validate(
        {
            "now": NOW,
            "token": token,
            "submission": {
                "goal_met": "yes",
                "revision": revision,
                "ratings": dict.fromkeys(
                    ("run_overall", "quality", "speed", "resource_efficiency"), score
                ),
            },
        }
    )


def _start(request_id: str) -> ModelAgentPerformanceReviewStoreStartTaskRequest:
    return ModelAgentPerformanceReviewStoreStartTaskRequest.model_validate(
        {
            "now": NOW,
            "request": {
                "request_id": request_id,
                "title": request_id,
                "goal": "Publish the edited text",
                "success_criteria": ["Proofread"],
                "category": "writing",
            },
        }
    )


def _finish(
    task_id: str, event: str, result: str, *, interrupted: bool = False
) -> ModelAgentPerformanceReviewStoreFinishTaskRequest:
    return ModelAgentPerformanceReviewStoreFinishTaskRequest.model_validate(
        {
            "now": NOW,
            "request": {
                "task_id": task_id,
                "result": result,
                "event_id": event,
                "interrupted": interrupted,
            },
        }
    )


def test_review_and_skip_survive_reopen_on_the_original_link(tmp_path: Path) -> None:
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path, sqlite_busy_timeout_ms=500
    )
    start = _start("report")
    with open_store(overlay, NOW.isoformat()) as db:
        task = start_task(db, start)
        token = review_token(db, task.task_id)
        with pytest.raises(AgentPerformanceReviewError) as premature:
            save_review(db, _submission(token, task.revision))
        assert premature.value.error.code == "task_not_finished"
        finished = finish_task(db, _finish(task.task_id, "finish", "Totals listed"))
        assert finished.review is None
        assert db.execute("SELECT COUNT(*) FROM task_reviews").fetchone()[0] == 0
        assert finished.result == "Totals listed"
        assert finished.status == "awaiting_review"
        skip = ModelAgentPerformanceReviewStoreSaveReviewRequest.model_validate(
            {"now": NOW, "token": token, "submission": {"skip": True}}
        )
        skipped = save_review(db, skip)
        assert skipped == finished
        assert save_review(db, skip) == finished
        records = db.execute(
            "SELECT payload_json FROM task_events WHERE task_id=? AND kind='skip'",
            (task.task_id,),
        ).fetchall()
        assert [
            ModelAgentPerformanceReviewSkipRecord.model_validate_json(row[0])
            for row in records
        ] == [
            ModelAgentPerformanceReviewSkipRecord(task_id=task.task_id, recorded_at=NOW)
        ]
        assert db.execute("SELECT COUNT(*) FROM task_reviews").fetchone()[0] == 0
        later_skip = skip.model_copy(update={"now": NOW + timedelta(seconds=2)})
        assert save_review(db, later_skip) == finished
        assert (
            db.execute("SELECT COUNT(*) FROM task_events WHERE kind='skip'").fetchone()[
                0
            ]
            == 2
        )
    with open_store(overlay, NOW.isoformat()) as db:
        assert review_token(db, task.task_id) == token
        pending = card(db, token)
        assert pending is not None
        assert pending.review is None
        assert card(db, SecretStr("unknown")) is None
        submitted = _submission(token, pending.revision)
        saved = save_review(db, submitted)
        assert saved.review is not None
        assert saved.review.ratings.model_dump() == {
            "run_overall": 4,
            "quality": 4,
            "speed": 4,
            "resource_efficiency": 4,
        }
        retry = submitted.model_copy(update={"now": NOW + timedelta(days=1)})
        assert save_review(db, retry) == saved
        assert save_review(db, skip) == saved
        with pytest.raises(AgentPerformanceReviewError) as overwrite:
            save_review(db, _submission(token, pending.revision, 2))
        assert overwrite.value.error.code == "review_exists"
        original_card = card(db, token)
        later = _finish(task.task_id, "later", "Extra work")
        assert finish_task(db, later) == saved
        assert (
            finish_task(db, _finish(task.task_id, "finish", "Totals listed")) == saved
        )
        assert finish_task(db, later) == saved
        assert start_task(db, start) == saved
        assert review_token(db, task.task_id) == token
        assert card(db, token) == original_card
        assert (
            db.execute(
                "SELECT COUNT(*) FROM task_events WHERE kind='finish'"
            ).fetchone()[0]
            == 2
        )
    with open_store(overlay, NOW.isoformat()) as db:
        frozen = card(db, token)
        assert frozen is not None
        assert frozen.status == "reviewed"
        assert frozen.result == "Totals listed"
        assert frozen.review == saved.review
        assert db.execute("SELECT COUNT(*) FROM task_reviews").fetchone()[0] == 1


def test_finish_replay_and_stale_review_leave_latest_result_intact(
    tmp_path: Path,
) -> None:
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path, sqlite_busy_timeout_ms=500
    )
    start = _start("rework")
    with open_store(overlay, NOW.isoformat()) as db:
        task = start_task(db, start)
        first = _finish(task.task_id, "f1", "First draft", interrupted=True)
        old = finish_task(db, first)
        assert old.status == "interrupted"
        token = review_token(db, task.task_id)
        first_card = card(db, token)
        assert first_card is not None
        assert first_card.result == "First draft"
        latest = finish_task(db, _finish(task.task_id, "f2", "Second draft"))
        assert latest.revision == old.revision + 1
        assert finish_task(db, first) == latest
        with pytest.raises(AgentPerformanceReviewError) as conflict:
            finish_task(db, _finish(task.task_id, "f1", "Unexpected replacement"))
        assert conflict.value.error.code == "request_conflict"
        assert review_token(db, task.task_id) == token
        changes = db.total_changes
        with pytest.raises(AgentPerformanceReviewError) as stale:
            save_review(db, _submission(token, old.revision))
        assert stale.value.error.code == "stale_card"
        pending = card(db, token)
        assert pending is not None
        assert pending.review is None
        assert pending.status == "awaiting_review"
        assert pending.result == "Second draft"
        assert db.total_changes == changes
        assert save_review(db, _submission(token, latest.revision)).review is not None


def test_identical_review_submissions_from_independent_connections_save_once(
    tmp_path: Path,
) -> None:
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path, sqlite_busy_timeout_ms=3000
    )
    start = _start("parallel")
    with open_store(overlay, NOW.isoformat()) as db:
        task = start_task(db, start)
        finished = finish_task(db, _finish(task.task_id, "f1", "Final draft"))
        token = review_token(db, task.task_id)
    submission = _submission(token, finished.revision)
    ready = Barrier(8)

    def save(seconds: int) -> datetime:
        with open_store(overlay, NOW.isoformat()) as db:
            ready.wait(timeout=5)
            request = submission.model_copy(
                update={"now": NOW + timedelta(seconds=seconds)}
            )
            result = save_review(db, request)
            assert result.review is not None
            return result.review.recorded_at

    with ThreadPoolExecutor(max_workers=8) as workers:
        times = set(workers.map(save, range(8)))
    assert len(times) == 1
    with open_store(overlay, NOW.isoformat()) as db:
        assert db.execute("SELECT COUNT(*) FROM task_reviews").fetchone()[0] == 1
        stored = card(db, token)
        assert stored is not None
        assert stored.review is not None
        assert stored.review.recorded_at in times


def test_interleaved_tasks_remain_separate(tmp_path: Path) -> None:
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path, sqlite_busy_timeout_ms=500
    )
    with open_store(overlay, NOW.isoformat()) as db:
        first = start_task(db, _start("first"))
        second = start_task(db, _start("second"))
        first_token, second_token = (
            review_token(db, task.task_id) for task in (first, second)
        )
        assert first_token != second_token
        finished_second = finish_task(
            db, _finish(second.task_id, "delivery", "Edited second")
        )
        finished_first = finish_task(
            db, _finish(first.task_id, "delivery", "Edited first")
        )
        saved_first = save_review(db, _submission(first_token, finished_first.revision))
        pending_second = card(db, second_token)
        assert pending_second is not None
        assert pending_second.review is None
        assert pending_second.result == "Edited second"
        saved_second = save_review(
            db, _submission(second_token, finished_second.revision)
        )
        assert saved_first.review == saved_second.review
        assert saved_first.review is not None
        assert (saved_first.result, saved_second.result) == (
            "Edited first",
            "Edited second",
        )
        first_card = card(db, first_token)
        assert first_card is not None
        assert first_card.result == "Edited first"
        assert (
            db.execute("SELECT COUNT(DISTINCT task_id) FROM task_reviews").fetchone()[0]
            == 2
        )


def test_review_of_long_task_needs_all_four_scores(tmp_path: Path) -> None:
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path, sqlite_busy_timeout_ms=500
    )
    with open_store(overlay, NOW.isoformat()) as db:
        start = _start("long")
        task = start_task(db, start)
        token = review_token(db, task.task_id)
        for revision in range(1, 51):
            latest = finish_task(
                db,
                _finish(
                    task.task_id, f"revision-{revision}", f"Edited draft {revision}"
                ),
            )
            assert latest.review is None
            assert latest.status == "awaiting_review"
        assert start_task(db, start) == latest
        assert db.execute("SELECT COUNT(*) FROM task_records").fetchone()[0] == 1
        with pytest.raises(ValidationError):
            ModelAgentPerformanceReviewStoreSaveReviewRequest.model_validate(
                {
                    "token": token,
                    "now": NOW,
                    "submission": {
                        "goal_met": "yes",
                        "revision": latest.revision,
                        "ratings": {"run_overall": 4},
                    },
                }
            )
        assert db.execute("SELECT COUNT(*) FROM task_reviews").fetchone()[0] == 0
        saved = save_review(db, _submission(token, latest.revision))
        assert saved.status == "reviewed"
        assert saved.result == "Edited draft 50"
        assert db.execute("SELECT COUNT(*) FROM task_reviews").fetchone()[0] == 1


def test_invalid_finish_and_lookup_leave_task_unchanged(tmp_path: Path) -> None:
    overlay = ModelAgentPerformanceReviewStoreOverlay(
        data_dir=tmp_path, sqlite_busy_timeout_ms=500
    )
    with open_store(overlay, NOW.isoformat()) as db:
        task = start_task(db, _start("draft"))
        token = review_token(db, task.task_id)
        original = card(db, token)
        with pytest.raises(ValidationError):
            _finish(task.task_id, "bad-result", "sk-" + "x" * 20)
        for invalid in ("", "task/other", "a" * 257):
            with pytest.raises(ValidationError):
                ModelAgentPerformanceReviewStoreReviewTokenRequest(task_id=invalid)
        assert card(db, token) == original
        assert (
            db.execute(
                "SELECT COUNT(*) FROM task_events WHERE kind='finish'"
            ).fetchone()[0]
            == 0
        )
