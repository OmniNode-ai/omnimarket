# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the models window of the onex TUI saves, and how it ended (OMN-26620 A17)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.cloud_provider_sync.model_cloud_part import ModelCloudPart
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_add_models import (
    ModelSetupAddModels,
    ModelSetupCloudKey,
)

__all__ = ["ModelSetupModelsSaved", "ModelSetupSaveModels"]


class ModelSetupSaveModels(ModelSetupAddModels):
    """The models ticked in the window, with the key that was typed there, if any."""

    #: The address of a server the person runs; none for a hosted provider.
    url: str | None = None


class ModelSetupModelsSaved(BaseModel):
    """How it ended."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Why it is not saved, for the window; None once it is.
    problem: str | None = None
    #: The provider refused, so nothing was stored.
    refused: bool = False
    #: Saved, but these did not pass their test.
    failures: tuple[str, ...] = ()
    #: What the command said about the cloud (OMN-28737).
    in_cloud: ModelCloudPart = ModelCloudPart()
    #: The key to offer for the cloud too; None when there is none to offer.
    for_cloud: ModelSetupCloudKey | None = None
