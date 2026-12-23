# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Transactional writes for native APR tasks."""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC
from pathlib import Path
from time import monotonic

from pydantic import SecretStr, ValidationError

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    EnumAgentPerformanceReviewErrorCode,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_records import (
    EnumAgentPerformanceReviewTaskStatus,
    ModelAgentPerformanceReviewCard,
    ModelAgentPerformanceReviewTask,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_review import (
    ModelAgentPerformanceReviewHumanReviewV1,
    ModelAgentPerformanceReviewSkip,
    ModelAgentPerformanceReviewSkipRecord,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
    ModelAgentPerformanceReviewStoreFinishTaskRequest,
    ModelAgentPerformanceReviewStoreSaveReviewRequest,
    ModelAgentPerformanceReviewStoreStartTaskRequest,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.private_files import (
    store_error,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.receipts import (
    find_receipt,
)


def _cap_busy_timeout(
    connection: sqlite3.Connection, configured_ms: int, deadline: float | None
) -> bool:
    """Return whether the call deadline limits the next SQLite lock wait."""
    if deadline is None:
        return False
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise store_error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)
    remaining_ms = int(remaining * 1000)
    # Connection setup may already have floored this call's budget to the
    # same whole millisecond. That wait is still limited by the deadline.
    if remaining_ms > configured_ms:
        return False
    connection.execute(f"PRAGMA busy_timeout = {remaining_ms}")
    return True


@contextmanager
def write_transaction(
    connection: sqlite3.Connection, deadline: float | None
) -> Iterator[None]:
    """Serialize one operation and keep both lock waits within its deadline."""
    limited = False
    try:
        if connection.in_transaction:
            raise store_error(EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE)
        configured_ms = int(connection.execute("PRAGMA busy_timeout").fetchone()[0])
        try:
            limited = _cap_busy_timeout(connection, configured_ms, deadline)
            connection.execute("BEGIN IMMEDIATE")
            try:
                if deadline is not None and monotonic() >= deadline:
                    raise store_error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)
                yield
                limited = _cap_busy_timeout(connection, configured_ms, deadline)
                connection.execute("COMMIT")
            finally:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
        finally:
            if deadline is not None:
                connection.execute(f"PRAGMA busy_timeout = {configured_ms}")
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if limited and code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise store_error(EnumAgentPerformanceReviewErrorCode.TIMEOUT) from None
        raise store_error(
            EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE
        ) from None


def start_task(
    connection: sqlite3.Connection,
    request: ModelAgentPerformanceReviewStoreStartTaskRequest,
) -> ModelAgentPerformanceReviewTask:
    """Create a task and its private token together, or return the current task on replay."""
    fields = request.request.model_dump()
    with write_transaction(connection, request.deadline):
        existing = connection.execute(
            "SELECT task_json FROM task_records WHERE request_id = ?",
            (request.request.request_id,),
        ).fetchone()
        if existing is not None:
            current = _decode_task(existing[0])
            if current.model_dump(include=set(fields)) != fields:
                raise store_error(
                    EnumAgentPerformanceReviewErrorCode.REQUEST_CONFLICT, "request_id"
                )
            return current

        parent_id = request.request.parent_task_id
        if (
            parent_id is not None
            and connection.execute(
                "SELECT 1 FROM task_records WHERE task_id = ?", (parent_id,)
            ).fetchone()
            is None
        ):
            raise store_error(
                EnumAgentPerformanceReviewErrorCode.TASK_NOT_FOUND, "parent_task_id"
            )

        task = ModelAgentPerformanceReviewTask(
            **fields,
            task_id="task_" + secrets.token_hex(18),
            status=EnumAgentPerformanceReviewTaskStatus.IN_PROGRESS,
            revision=1,
            created_at=request.now,
            updated_at=request.now,
        )
        timestamp = request.now.isoformat()
        connection.execute(
            "INSERT INTO task_records (task_id, request_id, task_json, created_at, updated_at, review_token) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                task.task_id,
                task.request_id,
                task.model_dump_json(),
                timestamp,
                timestamp,
                secrets.token_urlsafe(24),
            ),
        )
        return task


def _decode_task(payload: str) -> ModelAgentPerformanceReviewTask:
    try:
        return ModelAgentPerformanceReviewTask.model_validate_json(payload)
    except ValidationError:
        raise store_error() from None


def _update_task(
    connection: sqlite3.Connection, task: ModelAgentPerformanceReviewTask
) -> None:
    connection.execute(
        "UPDATE task_records SET task_json = ?, updated_at = ? WHERE task_id = ?",
        (task.model_dump_json(), task.updated_at.isoformat(), task.task_id),
    )


def finish_task(
    connection: sqlite3.Connection,
    request: ModelAgentPerformanceReviewStoreFinishTaskRequest,
) -> ModelAgentPerformanceReviewTask:
    event = request.request
    with write_transaction(connection, request.deadline):
        row = connection.execute(
            "SELECT task_json FROM task_records WHERE task_id = ?", (event.task_id,)
        ).fetchone()
        if row is None:
            raise store_error(EnumAgentPerformanceReviewErrorCode.TASK_NOT_FOUND)
        task = _decode_task(row[0])
        recorded = connection.execute(
            "SELECT kind, payload_json FROM task_events WHERE task_id = ? AND event_id = ?",
            (task.task_id, event.event_id),
        ).fetchone()
        payload = event.model_dump_json()
        if recorded is not None:
            if recorded[0] != "finish" or recorded[1] != payload:
                raise store_error(
                    EnumAgentPerformanceReviewErrorCode.REQUEST_CONFLICT, "event_id"
                )
            return task
        connection.execute(
            "INSERT INTO task_events (task_id, event_id, kind, source, payload_json, created_at) "
            "VALUES (?, ?, 'finish', 'agent-reported', ?, ?)",
            (task.task_id, event.event_id, payload, request.now.isoformat()),
        )
        # Later agent updates remain in the event history. A human verdict stays
        # attached to the result and revision that were visible when it was saved.
        if task.review is not None:
            return task
        status = (
            EnumAgentPerformanceReviewTaskStatus.INTERRUPTED
            if event.interrupted
            else EnumAgentPerformanceReviewTaskStatus.AWAITING_REVIEW
        )
        updated = task.model_copy(
            update={
                "status": status,
                "result": event.result,
                "run_details": event.run_details,
                "revision": task.revision + 1,
                "updated_at": request.now,
            }
        )
        _update_task(connection, updated)
        return updated


def review_token(connection: sqlite3.Connection, task_id: str) -> SecretStr:
    try:
        row = connection.execute(
            "SELECT review_token FROM task_records WHERE task_id = ?", (task_id,)
        ).fetchone()
    except sqlite3.Error:
        raise store_error() from None
    if row is None:
        raise store_error(EnumAgentPerformanceReviewErrorCode.TASK_NOT_FOUND)
    if not isinstance(row[0], str) or not row[0]:
        raise store_error()
    return SecretStr(row[0])


def _task_for_token(
    connection: sqlite3.Connection, token: SecretStr
) -> ModelAgentPerformanceReviewTask | None:
    try:
        row = connection.execute(
            "SELECT task_json FROM task_records WHERE review_token = ?",
            (token.get_secret_value(),),
        ).fetchone()
    except sqlite3.Error:
        raise store_error() from None
    return None if row is None else _decode_task(row[0])


def card(
    connection: sqlite3.Connection, token: SecretStr
) -> ModelAgentPerformanceReviewCard | None:
    task = _task_for_token(connection, token)
    if task is None:
        return None
    return ModelAgentPerformanceReviewCard.model_validate(
        task.model_dump(include=set(ModelAgentPerformanceReviewCard.model_fields))
    )


def save_review(
    connection: sqlite3.Connection,
    request: ModelAgentPerformanceReviewStoreSaveReviewRequest,
    *,
    delegation_state_root: Path | None = None,
) -> ModelAgentPerformanceReviewTask:
    # Read receipt files before taking the write lock.
    receipt = None
    if not isinstance(request.submission, ModelAgentPerformanceReviewSkip):
        pending = _task_for_token(connection, request.token)
        if pending is not None and pending.delegation_correlation_id is not None:
            receipt = find_receipt(
                delegation_state_root,
                pending.delegation_correlation_id,
                deadline=request.deadline,
            )
    with write_transaction(connection, request.deadline):
        task = _task_for_token(connection, request.token)
        if task is None:
            raise store_error(EnumAgentPerformanceReviewErrorCode.TASK_NOT_FOUND)
        submission = request.submission
        if isinstance(submission, ModelAgentPerformanceReviewSkip):
            skip = ModelAgentPerformanceReviewSkipRecord(
                task_id=task.task_id, recorded_at=request.now
            )
            # Each skip records the task, instant and rubric. Replaying that event
            # uses the same key. '/' keeps the key disjoint from agent event IDs.
            event_id = (
                f"skip/{skip.rubric_version}/{request.now.astimezone(UTC).isoformat()}"
            )
            if (
                connection.execute(
                    "SELECT 1 FROM task_events WHERE task_id = ? AND event_id = ?",
                    (task.task_id, event_id),
                ).fetchone()
                is not None
            ):
                return task
            if task.review is not None:
                raise store_error(EnumAgentPerformanceReviewErrorCode.REVIEW_EXISTS)
            connection.execute(
                "INSERT INTO task_events (task_id, event_id, kind, source, payload_json, created_at) "
                "VALUES (?, ?, 'skip', 'human', ?, ?)",
                (
                    task.task_id,
                    event_id,
                    skip.model_dump_json(),
                    request.now.isoformat(),
                ),
            )
            return task
        if task.status == EnumAgentPerformanceReviewTaskStatus.IN_PROGRESS:
            raise store_error(EnumAgentPerformanceReviewErrorCode.TASK_NOT_FINISHED)
        if submission.revision != task.revision:
            raise store_error(
                EnumAgentPerformanceReviewErrorCode.STALE_CARD, "revision"
            )
        review = ModelAgentPerformanceReviewHumanReviewV1(
            goal_met=submission.goal_met,
            failure_reasons=submission.failure_reasons,
            ratings=submission.ratings,
            recorded_at=request.now,
        )
        if task.review is not None:
            if (
                review.model_copy(update={"recorded_at": task.review.recorded_at})
                != task.review
            ):
                raise store_error(EnumAgentPerformanceReviewErrorCode.REVIEW_EXISTS)
            return task
        connection.execute(
            "INSERT INTO task_reviews (task_id, review_json, recorded_at) VALUES (?, ?, ?)",
            (task.task_id, review.model_dump_json(), request.now.isoformat()),
        )
        reviewed = task.model_copy(
            update={
                "status": EnumAgentPerformanceReviewTaskStatus.REVIEWED,
                "review": review,
                "delegation_receipt": receipt,
                "updated_at": request.now,
            }
        )
        _update_task(connection, reviewed)
        return reviewed
