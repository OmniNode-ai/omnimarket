# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of node_runtime_resources_render_compute (OMN-28109)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.runtime_resources.model_container_resources import (
    ModelNodeResources,
)
from omnimarket.models.runtime_resources.model_runtime_resources_settings import (
    ModelRuntimeResourcesSettings,
)


class ModelRuntimeResourcesRenderRequest(BaseModel):
    """A manifest, the environment it is applied to, each named node's contract default and the store's overrides."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    manifest: str
    environment: str = Field(min_length=1)
    defaults: dict[str, ModelNodeResources]
    overrides: ModelRuntimeResourcesSettings = Field(
        default_factory=lambda: ModelRuntimeResourcesSettings({})
    )


class ModelRuntimeResourcesRenderResult(BaseModel):
    """The manifest with every quantity written in, and which of them the store set."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    manifest: str
    filled: int
    overridden: tuple[str, ...] = ()


__all__ = ["ModelRuntimeResourcesRenderRequest", "ModelRuntimeResourcesRenderResult"]
