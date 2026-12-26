# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one native store request against its own SQLite connection."""

import sqlite3
from typing import assert_never

from omnibase_spi.protocols.core.protocol_clock import ProtocolClock

import omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry as entry
from omnimarket.models.agent_performance_review.model_agent_performance_review_form import (
    ModelAgentPerformanceReviewStoreOverlay,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.handlers.sqlite_connection_adapter import (
    open_store,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.export import (
    export_page,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.private_files import (
    store_error,
)
from omnimarket.nodes.node_agent_performance_review_store_effect.sqlite_store.tasks import (
    card,
    finish_task,
    review_token,
    save_review,
    start_task,
)


def dispatch_store_request(
    request: entry.ModelAgentPerformanceReviewStoreRequest,
    *,
    overlay: ModelAgentPerformanceReviewStoreOverlay,
    clock: ProtocolClock,
) -> entry.ModelAgentPerformanceReviewStoreResult:
    """Apply migrations on open and preserve the caller's event times and deadline."""
    body = request.body
    with open_store(overlay, clock.now().isoformat(), deadline=body.deadline) as db:
        match body:
            case entry.ModelAgentPerformanceReviewStoreOpenRequest():
                try:
                    version = db.execute(
                        "SELECT MAX(version) FROM schema_migrations"
                    ).fetchone()[0]
                except sqlite3.Error:
                    raise store_error() from None
                return entry.ModelAgentPerformanceReviewStoreResult(
                    body=entry.ModelAgentPerformanceReviewStoreOpenResult(
                        schema_version=version
                    )
                )
            case entry.ModelAgentPerformanceReviewStoreStartTaskRequest():
                return entry.ModelAgentPerformanceReviewStoreResult(
                    body=entry.ModelAgentPerformanceReviewStoreStartTaskResult(
                        task=start_task(db, body)
                    )
                )
            case entry.ModelAgentPerformanceReviewStoreFinishTaskRequest():
                return entry.ModelAgentPerformanceReviewStoreResult(
                    body=entry.ModelAgentPerformanceReviewStoreFinishTaskResult(
                        task=finish_task(db, body)
                    )
                )
            case entry.ModelAgentPerformanceReviewStoreReviewTokenRequest():
                return entry.ModelAgentPerformanceReviewStoreResult(
                    body=entry.ModelAgentPerformanceReviewStoreReviewTokenResult(
                        token=review_token(db, body.task_id)
                    )
                )
            case entry.ModelAgentPerformanceReviewStoreCardRequest():
                return entry.ModelAgentPerformanceReviewStoreResult(
                    body=entry.ModelAgentPerformanceReviewStoreCardResult(
                        card=card(db, body.token)
                    )
                )
            case entry.ModelAgentPerformanceReviewStoreSaveReviewRequest():
                return entry.ModelAgentPerformanceReviewStoreResult(
                    body=entry.ModelAgentPerformanceReviewStoreSaveReviewResult(
                        task=save_review(
                            db,
                            body,
                            delegation_state_root=overlay.delegation_state_root,
                        )
                    )
                )
            case entry.ModelAgentPerformanceReviewStoreExportRequest():
                return entry.ModelAgentPerformanceReviewStoreResult(
                    body=export_page(db, body)
                )
            case _:
                assert_never(body)
