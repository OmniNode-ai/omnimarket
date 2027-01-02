# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How the handlers of the onex TUI read the cloud part of a command (OMN-28737)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.cloud_provider_sync.model_cloud_part import ModelCloudPart

__all__ = ["ProtocolCloudEnd"]


class ProtocolCloudEnd(Protocol):
    """Reads how the cloud part ended from what a command wrote (OMN-28737)."""

    def handle(self, said: str) -> ModelCloudPart:
        """The last cloud part; an empty one when there is none."""
        raise NotImplementedError
