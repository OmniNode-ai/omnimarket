# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Who decides which waiting run is freed and which cancelled run starts again (OMN-28167)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_superseded_run_cancel_effect.models.model_run_line import (
    ModelRunLineDecision,
    ModelRunLineRequest,
)


class ProtocolRunLineDecide(Protocol):
    def handle(self, request: ModelRunLineRequest) -> ModelRunLineDecision:
        """The runs to cancel, to start again and to read more about."""
        ...
