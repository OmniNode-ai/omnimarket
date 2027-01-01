# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads how a cloud run ended: its answer, a line for the person, and where the task runs."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.nodes.node_hook_delegate_effect.models.model_cloud_run_end import (
    CloudOutcome,
    ModelCloudRunEnd,
)


@runtime_checkable
class ProtocolCloudRunEnd(Protocol):
    """Decides whether the task may also run on this computer (Amendment 26)."""

    def handle(self, request: ModelCloudRunEnd) -> CloudOutcome:
        """The answer or a line for the person, and whether the task runs here."""
