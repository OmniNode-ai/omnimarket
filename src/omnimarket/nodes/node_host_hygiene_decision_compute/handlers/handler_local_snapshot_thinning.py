# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerLocalSnapshotThinning: which Time Machine local snapshots to delete, as a pure function.

Definition-B compute: ``handle(request) -> decision``. No clock, no I/O, no
literal setting: keep count, free-space bar and the mounted names are inputs.
"""

from __future__ import annotations

from omnimarket.models.model_local_snapshot_thinning import (
    ModelLocalSnapshotThinningDecision,
    ModelLocalSnapshotThinningRequest,
)


def decide_snapshot_thinning(
    request: ModelLocalSnapshotThinningRequest,
) -> ModelLocalSnapshotThinningDecision:
    """Delete the oldest snapshots beyond the newest N while free space is low."""
    ordered = tuple(sorted(request.snapshots, key=lambda s: (s.date, s.name)))
    if request.free_percent >= request.thin_below_free_percent:
        return ModelLocalSnapshotThinningDecision(
            delete=(), kept=ordered, reason="free_space_ok"
        )
    protected = (
        ordered[max(0, len(ordered) - request.keep_newest) :]
        if request.keep_newest
        else ()
    )
    mounted = set(request.mounted_names)
    delete = tuple(s for s in ordered if s not in protected and s.name not in mounted)
    kept = tuple(s for s in ordered if s not in delete)
    return ModelLocalSnapshotThinningDecision(
        delete=delete, kept=kept, reason="thinned" if delete else "free_space_ok"
    )


class HandlerLocalSnapshotThinning:
    """ONEX handler for the local snapshot thinning decision."""

    def handle(
        self, request: ModelLocalSnapshotThinningRequest
    ) -> ModelLocalSnapshotThinningDecision:
        return decide_snapshot_thinning(request)
