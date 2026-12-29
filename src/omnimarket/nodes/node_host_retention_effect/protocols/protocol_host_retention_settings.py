# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings reading the handlers of the host retention node ask their container for."""

from __future__ import annotations

from typing import Any, Protocol

from omnimarket.nodes.node_host_retention_effect.models.model_host_retention_settings import (
    ModelHostRetentionSettings,
    ModelHostRetentionSettingsRequest,
)


class ProtocolHostRetentionSettings(Protocol):
    """Read a host's settings, or the paths one row declares."""

    def handle(
        self, request: ModelHostRetentionSettingsRequest
    ) -> ModelHostRetentionSettings: ...


# A Protocol is the container's service key; it is never instantiated.
SETTINGS_PROTOCOL: type[Any] = ProtocolHostRetentionSettings
