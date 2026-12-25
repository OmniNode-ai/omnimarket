# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Page through saved human reviews and recorded skips in task ID order."""

import sqlite3
from contextlib import closing
from time import monotonic

from pydantic import ValidationError

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    EnumAgentPerformanceReviewErrorCode,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_records import (
    ModelAgentPerformanceReviewExportLine,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
    ModelAgentPerformanceReviewStoreExportRequest,
    ModelAgentPerformanceReviewStoreExportResult,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.private_files import (
    store_error,
)

# task_json holds the snapshot frozen when a review was saved. Later finish events
# remain in the event history and must not replace the result the person rated.
_PAGE = """
SELECT json_set(t.task_json, '$.skip_count', COUNT(s.event_id))
FROM task_records AS t
LEFT JOIN task_reviews AS r ON r.task_id = t.task_id
LEFT JOIN task_events AS s ON s.task_id = t.task_id AND s.kind = 'skip'
WHERE t.task_id > ? AND (r.task_id IS NOT NULL OR s.event_id IS NOT NULL)
GROUP BY t.task_id
ORDER BY t.task_id
LIMIT ?
"""


def export_page(
    connection: sqlite3.Connection,
    request: ModelAgentPerformanceReviewStoreExportRequest,
) -> ModelAgentPerformanceReviewStoreExportResult:
    deadline = request.deadline
    if deadline is not None:
        # A mostly unrated history can take longer to scan than to serialize.
        connection.set_progress_handler(lambda: monotonic() >= deadline, 1000)
    try:
        lines: list[ModelAgentPerformanceReviewExportLine] = []
        next_after_task_id = None
        with closing(
            connection.execute(_PAGE, (request.after_task_id or "", request.limit + 1))
        ) as rows:
            for (payload,) in rows:
                if deadline is not None and monotonic() >= deadline:
                    raise store_error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)
                if len(lines) == request.limit:
                    next_after_task_id = lines[-1].task_id
                    break
                lines.append(
                    ModelAgentPerformanceReviewExportLine.model_validate_json(payload)
                )
        if deadline is not None and monotonic() >= deadline:
            raise store_error(EnumAgentPerformanceReviewErrorCode.TIMEOUT)
        return ModelAgentPerformanceReviewStoreExportResult(
            lines=tuple(lines), next_after_task_id=next_after_task_id
        )
    except sqlite3.Error:
        if deadline is not None and monotonic() >= deadline:
            raise store_error(EnumAgentPerformanceReviewErrorCode.TIMEOUT) from None
        raise store_error() from None
    except ValidationError:
        raise store_error() from None
    finally:
        if deadline is not None:
            connection.set_progress_handler(None, 0)
