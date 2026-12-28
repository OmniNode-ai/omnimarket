# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of node_ownerless_merge_count_compute."""

from __future__ import annotations

from datetime import datetime

from omnimarket.models.model_ownerless_merge_count import (
    ModelNamedMerge,
    ModelOwnerlessMergeCountComputeRequest,
    ModelOwnerlessMergeCountComputeResult,
)


class HandlerOwnerlessMergeCountCompute:
    """Handler of the node."""

    def handle(
        self,
        request: ModelOwnerlessMergeCountComputeRequest,
    ) -> ModelOwnerlessMergeCountComputeResult:
        ownerless_merges_value = ownerless_merges(
            state_read=request.state_read,
            now=request.now,
            changes=request.changes,
        )
        return ModelOwnerlessMergeCountComputeResult(
            ownerless_merges=ownerless_merges_value,
        )


def ownerless_merges(
    state_read: bool,
    now: datetime,
    changes: tuple[ModelNamedMerge, ...],
) -> int | None:
    """Give the number of merged changes without an owner, or None when it cannot be told.

    state_read is True when the report read the state that says which changes are merged.
    now is the instant the report is made for.
    changes holds one entry for each change that some job named, and may be empty. The
    fields of an entry:
    - merged_at: the time the change was merged, or None when it is not known to be merged.
    - first_owner: the version that owns the change, or None when nobody owns it.

    When state_read is False, give None, whatever the changes say.
    Otherwise give the number of entries whose merged_at is not None and is not after now
    and whose first_owner is None. A change merged exactly at now counts. Every entry is one
    change, so two entries with equal values count twice. With no such entry, also with an
    empty changes, give 0, never None.
    """
    if not state_read:
        return None
    return sum(
        1
        for change in changes
        if change.merged_at is not None
        and change.merged_at <= now
        and change.first_owner is None
    )
