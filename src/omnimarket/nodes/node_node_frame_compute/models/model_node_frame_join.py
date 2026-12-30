# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The join request of node_node_frame_compute: one node with several generated decisions."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_code_job import EnumCodeNodeKind
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout import (
    ModelNodeFrameLayoutRequest,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout_documents import (
    ModelFrameLayoutContractFacts,
    ModelFrameLayoutMetadata,
)

_STRICT = ConfigDict(frozen=True, extra="forbid")


class ModelFrameJoinMember(BaseModel):
    """One operation of the joined node and the layout request that writes it."""

    model_config = _STRICT

    operation: str = Field(min_length=1)
    primary: bool = Field(
        description="Exactly one member is primary: default handler, top-level "
        "references and the on-demand command."
    )
    layout: ModelNodeFrameLayoutRequest = Field(
        description="A complete layout request whose documents are null."
    )


class ModelFrameJoinDocstring(BaseModel):
    """The docstring of one joined types or protocol file."""

    model_config = _STRICT

    path: str
    docstring: str


class ModelFrameJoinDocuments(BaseModel):
    """The document facts of the joined node.

    In ``contract.runtime_dispatch.on_demand.command`` the texts ``{handler_module}`` and ``{handler_class}``
    stand for the primary handler at its final place.
    """

    model_config = _STRICT

    header: tuple[str, ...]
    contract: ModelFrameLayoutContractFacts
    metadata: ModelFrameLayoutMetadata
    timeout_ms: int | None = Field(description="descriptor.timeout_ms, or none.")
    ticket: str | None = Field(description="metadata.ticket, or none.")


class ModelNodeFrameJoinRequest(BaseModel):
    """The destination node, its members in order and its documents. No field has a default."""

    model_config = _STRICT

    node_name: str = Field(min_length=1, pattern=r"^[A-Z][A-Za-z0-9]*$")
    package_root: str = Field(pattern=r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)*$")
    node_kind: EnumCodeNodeKind
    members: tuple[ModelFrameJoinMember, ...]
    docstrings: tuple[ModelFrameJoinDocstring, ...]
    documents: ModelFrameJoinDocuments | None


class ModelFrameJoinPart(BaseModel):
    """One top-level class of one member's types or protocol file."""

    model_config = _STRICT

    position: int = Field(ge=0, description="The member's place in the request.")
    path: str
    name: str
    digest: str = Field(description="SHA-256 of the class text, decorators included.")


__all__ = [
    "ModelFrameJoinDocstring",
    "ModelFrameJoinDocuments",
    "ModelFrameJoinMember",
    "ModelFrameJoinPart",
    "ModelNodeFrameJoinRequest",
]
