# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Load this instance's overlay: a pinned instance asks the settings store under its own name (OMN-28101)."""

from __future__ import annotations

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_snapshot_overlay import (
    OVERLAY_FILE_ENV,
    OVERLAY_ID,
    PINNED_OVERLAY_ID,
    ModelSnapshotOverlay,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_snapshot_overlay_load import (
    ModelSnapshotOverlayLoadRequest,
)


class HandlerSnapshotOverlayLoad:
    """The store's record of this instance, else its file."""

    def handle(self, request: ModelSnapshotOverlayLoadRequest) -> ModelSnapshotOverlay:
        if request.environ.get(OVERLAY_FILE_ENV, "").strip():
            return load_structured_overlay(
                PINNED_OVERLAY_ID,
                ModelSnapshotOverlay,
                request.environ,
                file_env=OVERLAY_FILE_ENV,
            )
        return load_structured_overlay(
            OVERLAY_ID, ModelSnapshotOverlay, request.environ
        )


__all__: list[str] = ["HandlerSnapshotOverlayLoad"]
