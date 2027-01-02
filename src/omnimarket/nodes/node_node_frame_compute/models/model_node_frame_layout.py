# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The layout request of node_node_frame_compute: where each declared type, export and document goes."""

from __future__ import annotations

import keyword

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelNodeFrameComputeRequest,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout_documents import (
    ModelFrameLayoutDocuments,
)

_STRICT = ConfigDict(frozen=True, extra="forbid")


class ModelFrameLayoutTypesFile(BaseModel):
    """One shared module of records and enums, in the order they are written."""

    model_config = _STRICT

    path: str = Field(description="Path from the repository root, under src/.")
    docstring: str
    names: tuple[str, ...] = Field(min_length=1)


class ModelFrameLayoutProtocolFile(BaseModel):
    """One shared module holding one service Protocol over the handler's ``handle``."""

    model_config = _STRICT

    path: str
    docstring: str
    name: str
    class_docstring: str
    handler_class: str = Field(description="The handler class that owns the Protocol.")
    runtime_checkable: bool


class ModelFrameLayoutExisting(BaseModel):
    """A name the repository already has: a declared enum, or a constant an alias uses."""

    model_config = _STRICT

    name: str
    module: str


class ModelFrameLayoutAlias(BaseModel):
    """The serialization alias of one record field, given by a declared constant."""

    model_config = _STRICT

    record: str
    field: str
    constant: str


class ModelFrameLayoutBodyDigest(BaseModel):
    """The SHA-256 of the UTF-8 source of one stored decision body."""

    model_config = _STRICT

    name: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ModelNodeFrameLayoutRequest(BaseModel):
    """One frame request and the declared place of everything it writes. No field has a default."""

    model_config = _STRICT

    frame: ModelNodeFrameComputeRequest
    types_files: tuple[ModelFrameLayoutTypesFile, ...] = Field(min_length=1)
    protocol_files: tuple[ModelFrameLayoutProtocolFile, ...] = Field(min_length=1)
    existing: tuple[ModelFrameLayoutExisting, ...]
    aliases: tuple[ModelFrameLayoutAlias, ...]
    handler_exports: tuple[str, ...]
    documents: ModelFrameLayoutDocuments | None
    body_digests: tuple[ModelFrameLayoutBodyDigest, ...]
    adapter_reference: str = Field(
        pattern=r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$",
        description="The class or function that registers the handler; never written here.",
    )
    entry_names: tuple[str, ...] = Field(
        min_length=1,
        description="The entry-point names, for an outside reader; never written here.",
    )

    @field_validator("adapter_reference")
    @classmethod
    def _names_no_keyword(cls, value: str) -> str:
        """The name after the colon must be one that a module can bind."""
        if keyword.iskeyword(value.partition(":")[2]):
            raise ValueError("the name after the colon is a Python keyword")
        return value


__all__ = [
    "ModelFrameLayoutAlias",
    "ModelFrameLayoutBodyDigest",
    "ModelFrameLayoutExisting",
    "ModelFrameLayoutProtocolFile",
    "ModelFrameLayoutTypesFile",
    "ModelNodeFrameLayoutRequest",
]
