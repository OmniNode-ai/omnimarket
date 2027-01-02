# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the ``node_plugin_tree_install_effect`` overlay document through (OMN-27515).

One setting: how many hours the installer keeps a branch install that clashes with main while its pull request is open.
No default lives in the repository: with no record the installer reads no limit.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelPluginTreeInstallOverlay(BaseModel):
    """The ``node_plugin_tree_install_effect`` overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    branch_hold_hours: float = Field(gt=0, strict=True, allow_inf_nan=False)


__all__ = ["ModelPluginTreeInstallOverlay"]
