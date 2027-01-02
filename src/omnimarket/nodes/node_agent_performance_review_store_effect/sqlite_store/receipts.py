# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Find the delegation receipt that carries a task's correlation id.

`onex delegate` writes one `runs/<run_id>/receipt.json` under its state root.
This module only reads those files. A missing, unreadable or unrelated file
leaves the review unattached; the task keeps its correlation id either way.
"""

from __future__ import annotations

import json
from pathlib import Path
from time import monotonic
from uuid import UUID

from pydantic import ValidationError

from omnimarket.config.state_root import (
    OnexStateRootUnconfiguredError,
    resolve_onex_state_root,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_receipt_ref import (
    ModelAgentPerformanceReviewReceiptRef,
)

_MAX_RECEIPT_BYTES = 1024 * 1024


def _state_root(configured: Path | None) -> Path | None:
    if configured is not None:
        return configured
    try:
        return resolve_onex_state_root(purpose="attaching a review to its receipt")
    except OnexStateRootUnconfiguredError:
        return None


def _modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _read(
    path: Path, correlation_id: UUID
) -> ModelAgentPerformanceReviewReceiptRef | None:
    try:
        with path.open("rb") as handle:
            payload = json.loads(handle.read(_MAX_RECEIPT_BYTES))
        if payload.get("correlation_id") != str(correlation_id):
            return None
        return ModelAgentPerformanceReviewReceiptRef(
            run_id=payload.get("run_id"),
            receipt_id=payload.get("receipt_id"),
            correlation_id=correlation_id,
        )
    except (OSError, ValueError, AttributeError, ValidationError):
        return None


def find_receipt(
    configured_root: Path | None,
    correlation_id: UUID,
    *,
    deadline: float | None = None,
) -> ModelAgentPerformanceReviewReceiptRef | None:
    """Return the newest receipt for this correlation id, if one is found in time."""
    root = _state_root(configured_root)
    if root is None:
        return None
    paths = sorted((root / "runs").glob("*/receipt.json"), key=_modified, reverse=True)
    for path in paths:
        if deadline is not None and monotonic() >= deadline:
            return None
        if (found := _read(path, correlation_id)) is not None:
            return found
    return None
