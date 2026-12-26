# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decide whether to warn about overdue changes and whether to start an install (OMN-28375)."""

from __future__ import annotations

from datetime import timedelta

from omnimarket.nodes.node_adoption_notice_compute.models.model_adoption_notice import (
    ModelAdoptionNoticeRequest,
    ModelAdoptionNoticeResult,
)


class HandlerAdoptionNotice:
    """The adoption notice decision: pure, no I/O, no clock."""

    def handle(self, request: ModelAdoptionNoticeRequest) -> ModelAdoptionNoticeResult:
        window = timedelta(minutes=request.window_minutes)
        overdue_changes = sorted(
            (
                change
                for change in request.missing
                if request.now - change.merged_at > window
            ),
            key=lambda change: (change.merged_at, change.commit),
        )
        overdue = tuple(change.commit for change in overdue_changes)
        oldest_minutes = (
            int((request.now - overdue_changes[0].merged_at).total_seconds() // 60)
            if overdue_changes
            else None
        )
        tried_at = request.last_try
        start_install = bool(request.missing) and (
            tried_at is None
            or request.now - tried_at > window
            or any(change.merged_at > tried_at for change in request.missing)
        )
        if not overdue:
            warn = False
            warned_commits: tuple[str, ...] = ()
            warned_error = None
        else:
            warn = (
                set(overdue) != set(request.last_warned_commits)
                or request.last_try_error != request.last_warned_error
            )
            warned_commits = overdue
            warned_error = request.last_try_error
        return ModelAdoptionNoticeResult(
            start_install=start_install,
            warn=warn,
            overdue=overdue,
            oldest_minutes=oldest_minutes,
            warned_commits=warned_commits,
            warned_error=warned_error,
        )


__all__: list[str] = ["HandlerAdoptionNotice"]
