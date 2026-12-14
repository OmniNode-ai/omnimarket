# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read port for the lane_work_workflow projection rows a session reader asks for (OMN-26316)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_projection_lane_work.models.model_lane_work_row import (
    ModelLaneWorkRow,
)

__all__ = ["ProtocolSessionLaneRows"]


@runtime_checkable
class ProtocolSessionLaneRows(Protocol):
    """The projection query behind a session's lanes: rows folded from lane-work-transition events."""

    def read_lane_rows(self, session_lane: str) -> list[ModelLaneWorkRow]:
        """The workflow rows of the lanes the session dispatched."""
