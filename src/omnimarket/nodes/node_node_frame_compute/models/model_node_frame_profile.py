# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command request variants. Nested frames retain the original plain input type."""

from __future__ import annotations

import keyword
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeRequest,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout import (
    ModelFrameLayoutBodyDigest,
    ModelNodeFrameLayoutRequest,
)


class ModelFrameLayoutOptions(BaseModel):
    """Only facts the generator cannot infer from the protocol and bodies."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    profile: Literal["local-compute-v1"]
    description: str = Field(pattern=r"\S")
    pack: str = Field(pattern=r"\S")
    caller: str = Field(pattern=r"\S")
    adapter_reference: str = Field(
        pattern=r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$",
        description="A module-level class or function to be supplied by the worker.",
    )
    body_digests: tuple[ModelFrameLayoutBodyDigest, ...] = Field(min_length=1)

    @field_validator("adapter_reference")
    @classmethod
    def _importable_names(cls, value: str) -> str:
        if any(keyword.iskeyword(part) for part in value.replace(":", ".").split(".")):
            raise ValueError("the adapter contains a Python keyword")
        return value


class ModelNodeFrameProfileRequest(ModelNodeFrameComputeRequest):
    """A frame with a required profile when this request variant is used."""

    layout: ModelFrameLayoutOptions


class ModelNodeFrameCommandRequest(
    RootModel[
        ModelNodeFrameComputeRequest
        | ModelNodeFrameProfileRequest
        | ModelNodeFrameLayoutRequest
    ]
):
    """Plain frame, frame with profile or a completely specified layout."""

    model_config = ConfigDict(frozen=True)


__all__ = [
    "ModelFrameLayoutOptions",
    "ModelNodeFrameCommandRequest",
    "ModelNodeFrameProfileRequest",
]
