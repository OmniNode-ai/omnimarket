# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Start, retry, and recover real SQLite tasks through the native store."""

from __future__ import annotations

import base64
import re
import sqlite3
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import SecretStr, TypeAdapter, ValidationError

from omnimarket.models.agent_performance_review.enum_agent_performance_review_category import (
    EnumAgentPerformanceReviewCategory,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
    EnumAgentPerformanceReviewErrorCode,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewFormAddress,
    ModelAgentPerformanceReviewStoreOverlay,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_requests import (
    AgentPerformanceReviewTaskId,
    ModelAgentPerformanceReviewStartRequest,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
    ModelAgentPerformanceReviewStoreStartTaskRequest,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.handlers.sqlite_connection_adapter import (
    open_store,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.tasks import (
    start_task,
)

pytestmark = pytest.mark.unit
NOW = datetime(2026, 4, 10, 9, tzinfo=UTC)


def _request(
    request_id: str = "request-1",
    *,
    title: str = "Summarize the report",
    parent_task_id: str | None = None,
    now: datetime = NOW,
    deadline: float | None = None,
) -> ModelAgentPerformanceReviewStoreStartTaskRequest:
    return ModelAgentPerformanceReviewStoreStartTaskRequest(
        request=ModelAgentPerformanceReviewStartRequest(
            request_id=request_id,
            title=title,
            goal="Give the team a short summary",
            success_criteria=("Retain the dates",),
            category=EnumAgentPerformanceReviewCategory.WRITING,
            parent_task_id=parent_task_id,
        ),
        now=now,
        deadline=deadline,
    )


def _overlay(directory: Path) -> ModelAgentPerformanceReviewStoreOverlay:
    return ModelAgentPerformanceReviewStoreOverlay(
        data_dir=directory, sqlite_busy_timeout_ms=3000
    )


def _token(connection: sqlite3.Connection, task_id: str) -> SecretStr:
    row = connection.execute(
        "SELECT review_token FROM task_records WHERE task_id = ?", (task_id,)
    ).fetchone()
    assert row is not None
    return SecretStr(row[0])


def _start_in_process(
    directory: Path, request_id: str, now: datetime
) -> tuple[str, str]:
    with open_store(_overlay(directory), now.isoformat()) as connection:
        task = start_task(connection, _request(request_id, now=now))
        token = _token(connection, task.task_id)
        address = ModelAgentPerformanceReviewFormAddress(
            base_url="http://127.0.0.1:8000", review_path_prefix="/review/"
        )
        return task.task_id, address.review_url(token)


def test_generated_task_id_cannot_accidentally_match_credential_pattern(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import secrets

    # The previous URL-safe generator could randomly produce this string, which
    # must remain invalid when supplied as an external task id.
    unsafe_random = "sk-" + "x" * 18
    with pytest.raises(ValidationError):
        TypeAdapter(AgentPerformanceReviewTaskId).validate_python(
            "task_" + unsafe_random
        )
    assert (
        TypeAdapter(AgentPerformanceReviewTaskId).validate_python("task_ab-c_d")
        == "task_ab-c_d"
    )
    monkeypatch.setattr(secrets, "token_urlsafe", lambda _size: unsafe_random)
    monkeypatch.setattr(secrets, "token_hex", lambda size: "a" * (size * 2))
    with open_store(_overlay(tmp_path), NOW.isoformat()) as db:
        task = start_task(db, _request())
    assert task.task_id == "task_" + "a" * 36


def test_start_task_is_idempotent_and_conflicts_on_changed_data(tmp_path: Path) -> None:
    with open_store(_overlay(tmp_path), NOW.isoformat()) as connection:
        created = start_task(connection, _request())
        assert re.fullmatch(r"task_[0-9a-f]{36}", created.task_id)
        assert created.status == "in_progress"
        assert created.revision == 1
        assert created.created_at == created.updated_at == NOW
        token = _token(connection, created.task_id).get_secret_value()
        assert len(base64.urlsafe_b64decode(token)) == 24
        assert token not in created.model_dump_json()
        initial_changes = connection.total_changes

        assert start_task(connection, _request(now=NOW + timedelta(days=1))) == created
        with pytest.raises(AgentPerformanceReviewError) as conflict:
            start_task(connection, _request(title="Write a different report"))
        assert (
            conflict.value.error.code
            == EnumAgentPerformanceReviewErrorCode.REQUEST_CONFLICT
        )
        assert connection.total_changes == initial_changes
        assert _token(connection, created.task_id).get_secret_value() == token


def test_start_replay_returns_same_task_and_review_url(tmp_path: Path) -> None:
    # Separate executor lifetimes exercise persistence across process restarts.
    with ProcessPoolExecutor(max_workers=1) as first:
        original = first.submit(_start_in_process, tmp_path, "request-1", NOW).result()
    tomorrow = NOW + timedelta(days=1)
    with ProcessPoolExecutor(max_workers=1) as second:
        replay = second.submit(
            _start_in_process, tmp_path, "request-1", tomorrow
        ).result()
    assert original == replay
    with open_store(_overlay(tmp_path), tomorrow.isoformat()) as connection:
        restored = start_task(connection, _request(now=tomorrow))
        assert restored.created_at == restored.updated_at == NOW


def test_replayed_start_returns_latest_task_without_writing(tmp_path: Path) -> None:
    with open_store(_overlay(tmp_path), NOW.isoformat()) as connection:
        created = start_task(connection, _request())
        later = NOW + timedelta(minutes=5)
        current = created.model_copy(update={"revision": 2, "updated_at": later})
        connection.execute(
            "UPDATE task_records SET task_json = ?, updated_at = ? WHERE task_id = ?",
            (current.model_dump_json(), later.isoformat(), current.task_id),
        )
        changes = connection.total_changes
        assert start_task(connection, _request(now=later)) == current
        assert connection.total_changes == changes


def test_parent_task_link_is_persisted(tmp_path: Path) -> None:
    with open_store(_overlay(tmp_path), NOW.isoformat()) as connection:
        with pytest.raises(AgentPerformanceReviewError) as missing:
            start_task(connection, _request("child", parent_task_id="missing"))
        assert (
            missing.value.error.code
            == EnumAgentPerformanceReviewErrorCode.TASK_NOT_FOUND
        )
        assert (
            connection.execute("SELECT COUNT(*) FROM task_records").fetchone()[0] == 0
        )
        parent = start_task(connection, _request())
        child_request = _request("child", parent_task_id=parent.task_id)
        child = start_task(connection, child_request)
        assert child.parent_task_id == parent.task_id
        assert child.task_id != parent.task_id
        assert _token(connection, child.task_id) != _token(connection, parent.task_id)
    with open_store(_overlay(tmp_path), NOW.isoformat()) as connection:
        assert start_task(connection, child_request) == child
        assert start_task(connection, _request()) == parent


def test_concurrent_starts_converge_and_isolate_distinct_requests(
    tmp_path: Path,
) -> None:
    ids = ["same", "other", "same", "third"]
    with ProcessPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(_start_in_process, tmp_path, key, NOW) for key in ids]
        results = [future.result() for future in futures]
    assert results[0] == results[2]
    assert len({task_id for task_id, _ in results}) == 3
    assert len({url for _, url in results}) == 3
    with open_store(_overlay(tmp_path), NOW.isoformat()) as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM task_records").fetchone()[0] == 3
        )


@pytest.mark.parametrize("remaining", [-1.0, 0.08], ids=["expired", "locked"])
def test_start_deadline_prevents_writes_and_restores_busy_timeout(
    tmp_path: Path, remaining: float
) -> None:
    overlay = _overlay(tmp_path)
    with (
        open_store(overlay, NOW.isoformat()) as holder,
        open_store(overlay, NOW.isoformat()) as connection,
    ):
        holder.execute("BEGIN IMMEDIATE")
        before = time.monotonic()
        with pytest.raises(AgentPerformanceReviewError) as timed_out:
            start_task(connection, _request(deadline=before + remaining))
        elapsed = time.monotonic() - before
        assert timed_out.value.error.code == EnumAgentPerformanceReviewErrorCode.TIMEOUT
        assert elapsed < 1.0
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 3000
        assert not connection.in_transaction
        assert (
            connection.execute("SELECT COUNT(*) FROM task_records").fetchone()[0] == 0
        )
        holder.execute("ROLLBACK")
        assert start_task(connection, _request()).revision == 1


def test_failing_write_rolls_back_and_connection_can_retry(tmp_path: Path) -> None:
    with open_store(_overlay(tmp_path), NOW.isoformat()) as connection:
        connection.execute(
            "CREATE TEMP TRIGGER fail_start AFTER INSERT ON task_records "
            "BEGIN SELECT RAISE(FAIL, 'injected failure'); END"
        )
        with pytest.raises(AgentPerformanceReviewError) as unavailable:
            start_task(connection, _request())
        assert (
            unavailable.value.error.code
            == EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE
        )
        assert not connection.in_transaction
        assert (
            connection.execute("SELECT COUNT(*) FROM task_records").fetchone()[0] == 0
        )
        connection.execute("DROP TRIGGER fail_start")
        assert start_task(connection, _request()).revision == 1


def test_shorter_configured_busy_timeout_is_preserved(tmp_path: Path) -> None:
    overlay = _overlay(tmp_path)
    with (
        open_store(overlay, NOW.isoformat()) as holder,
        open_store(overlay, NOW.isoformat()) as connection,
    ):
        connection.execute("PRAGMA busy_timeout = 25")
        holder.execute("BEGIN IMMEDIATE")
        before = time.monotonic()
        with pytest.raises(AgentPerformanceReviewError) as unavailable:
            start_task(connection, _request(deadline=before + 4))
        assert time.monotonic() - before < 1.0
        assert (
            unavailable.value.error.code
            == EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE
        )
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 25
        assert (
            connection.execute("SELECT COUNT(*) FROM task_records").fetchone()[0] == 0
        )


def test_expiry_after_insert_rolls_back_before_commit(tmp_path: Path) -> None:
    with open_store(_overlay(tmp_path), NOW.isoformat()) as connection:
        deadline = time.monotonic() + 0.20

        def delay_write() -> int:
            time.sleep(max(0, deadline - time.monotonic()) + 0.01)
            return 0

        connection.create_function("delay_write", 0, delay_write)
        connection.execute(
            "CREATE TEMP TRIGGER delay_start AFTER INSERT ON task_records "
            "BEGIN SELECT delay_write(); END"
        )
        with pytest.raises(AgentPerformanceReviewError) as timed_out:
            start_task(connection, _request(deadline=deadline))
        assert timed_out.value.error.code == EnumAgentPerformanceReviewErrorCode.TIMEOUT
        assert not connection.in_transaction
        assert connection.execute("PRAGMA busy_timeout").fetchone()[0] == 3000
        assert (
            connection.execute("SELECT COUNT(*) FROM task_records").fetchone()[0] == 0
        )
