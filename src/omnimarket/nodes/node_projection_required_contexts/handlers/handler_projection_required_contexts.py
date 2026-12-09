# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pure fold over one branch-protection audit event (OMN-26316).

Rule 7a: ``handle(event) -> result``, no clock, broker or database. The writer beside it is the entry the runtime calls.
"""

from __future__ import annotations

from omnimarket.nodes.node_projection_required_contexts.models import (
    ModelRequiredContextsAuditEvent,
    ModelRequiredContextsProjectionResult,
    ModelRequiredContextsRow,
)


class HandlerProjectionRequiredContexts:
    """Folds one audit event into one row per repository and branch it read."""

    def handle(
        self, request: ModelRequiredContextsAuditEvent
    ) -> ModelRequiredContextsProjectionResult:
        return ModelRequiredContextsProjectionResult(
            audited_at=request.audited_at,
            rows=tuple(
                ModelRequiredContextsRow(
                    repo=entry.repo,
                    branch=entry.branch,
                    contexts=entry.contexts,
                    audited_at=request.audited_at,
                )
                for entry in request.required_contexts
            ),
        )


__all__ = ["HandlerProjectionRequiredContexts"]
