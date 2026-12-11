# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Load the deployment binding; an absent overlay refuses dispatch."""

from omnimarket.handlers.node_overlay_reader import load_structured_overlay

from .models.model_lane_dispatch_effect import ModelLaneDispatchOverlay

OVERLAY_FILE_ENV = "LANE_DISPATCH_OVERLAY_PATH"


def load_dispatch_overlay() -> ModelLaneDispatchOverlay:
    """The lane_dispatch overlay; ``LANE_DISPATCH_OVERLAY_PATH`` pins the file, else the declared roots are searched."""
    return load_structured_overlay(
        "lane_dispatch", ModelLaneDispatchOverlay, file_env=OVERLAY_FILE_ENV
    )
