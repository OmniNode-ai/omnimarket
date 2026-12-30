# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the settings reading of the host retention node takes and answers."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetention,
    ModelHostRetentionOverlay,
)


class RefusalError(Exception):
    """The overlay or contract declares something unsafe; nothing was read or removed."""


class ModelHostRetentionSettingsRequest(BaseModel):
    """Which settings to read.

    With ``declared_paths_of`` the answer holds the paths that row declares and no overlay is read. Otherwise the overlay is
    read, from ``overlay_file`` when given; with ``written_host`` the answer also names the paths that host's row writes with
    ``~``, before they are expanded.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    overlay_file: str = ""
    written_host: str = ""
    declared_paths_of: ModelHostRetention | None = None


class ModelHostRetentionSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    overlay: ModelHostRetentionOverlay | None = None
    declared_paths: tuple[str, ...] = ()
    home_written: tuple[str, ...] = ()
