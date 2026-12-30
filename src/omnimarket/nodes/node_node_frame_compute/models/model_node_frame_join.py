# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The join request of node_node_frame_compute: one node with several generated decisions."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_code_job import EnumCodeNodeKind
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout import (
    ModelNodeFrameLayoutRequest,
)
from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_layout_documents import (
    ModelFrameLayoutCapabilities,
    ModelFrameLayoutEventBus,
    ModelFrameLayoutOnDemand,
    ModelFrameLayoutReplay,
    ModelFrameLayoutVersion,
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


class ModelFrameJoinDescriptor(BaseModel):
    """The contract's descriptor block. A null key is not written."""

    model_config = _STRICT

    node_archetype: str
    purity: str
    idempotent: bool
    runtime_profiles: tuple[str, ...] | None


class ModelFrameJoinDispatch(BaseModel):
    """The contract's runtime_dispatch block. A null key is not written."""

    model_config = _STRICT

    addressable: bool | None
    invocation_mode: str | None
    reason: str | None
    external_trigger: str | None
    on_demand: ModelFrameLayoutOnDemand | None


class ModelFrameJoinContractMetadata(BaseModel):
    """The contract's metadata block. A null key is not written."""

    model_config = _STRICT

    description: str | None
    author: str | None
    license: str | None
    created: str | None
    transport_type: str | None
    tags: tuple[str, ...] | None


class ModelFrameJoinContractFacts(BaseModel):
    """Every contract value of the joined node that neither a frame nor a member supplies.

    No field has a default. A null value means that its key is not written.
    """

    model_config = _STRICT

    contract_name: str | None
    node_name: str | None
    lifecycle: str
    node_type: str
    runtime_profiles: tuple[str, ...] | None = Field(
        description="The root key, apart from descriptor.runtime_profiles."
    )
    contract_version: ModelFrameLayoutVersion
    node_version: ModelFrameLayoutVersion
    description: str
    input_description: str
    output_description: str
    routing_strategy: str
    descriptor: ModelFrameJoinDescriptor
    runtime_dispatch: ModelFrameJoinDispatch
    event_bus: ModelFrameLayoutEventBus
    replay: ModelFrameLayoutReplay | None
    metadata: ModelFrameJoinContractMetadata


class ModelFrameJoinMetadata(BaseModel):
    """Every metadata.yaml value that is not read from a frame. A null key is not written."""

    model_config = _STRICT

    version: str
    description: str
    omnibase_core_compat: str | None
    capabilities: ModelFrameLayoutCapabilities
    dependencies: tuple[str, ...]
    authors: tuple[str, ...]
    license: str
    tags: tuple[str, ...]
    pack: str
    display_name: str
    node_role: str


class ModelFrameJoinKeyOrder(BaseModel):
    """The order in which the keys of one written mapping stand."""

    model_config = _STRICT

    document: Literal["contract.yaml", "metadata.yaml"]
    path: str = Field(description='Dotted keys to the mapping; "" is the document.')
    keys: tuple[str, ...] = Field(description="Exactly the written keys, in order.")


class ModelFrameJoinImport(BaseModel):
    """One ``from`` import of one written file."""

    model_config = _STRICT

    path: str
    module: str


class ModelFrameJoinDocuments(BaseModel):
    """The document facts of the joined node.

    In ``contract.runtime_dispatch.on_demand.command`` the texts ``{handler_module}`` and ``{handler_class}``
    stand for the primary handler at its final place.
    """

    model_config = _STRICT

    header: tuple[str, ...] = Field(description="Comment lines of contract.yaml.")
    metadata_header: tuple[str, ...] = Field(
        description="Comment lines of metadata.yaml."
    )
    contract: ModelFrameJoinContractFacts
    metadata: ModelFrameJoinMetadata
    timeout_ms: int | None = Field(description="descriptor.timeout_ms, or none.")
    ticket: str | None = Field(description="metadata.ticket, or none.")
    key_orders: tuple[ModelFrameJoinKeyOrder, ...] = Field(
        description="Mappings whose keys stand in another order than the program's."
    )


class ModelNodeFrameJoinRequest(BaseModel):
    """The destination node, its members in order and its documents. No field has a default."""

    model_config = _STRICT

    node_name: str = Field(min_length=1, pattern=r"^[A-Z][A-Za-z0-9]*$")
    package_root: str = Field(pattern=r"^[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*)*$")
    node_kind: EnumCodeNodeKind
    members: tuple[ModelFrameJoinMember, ...]
    docstrings: tuple[ModelFrameJoinDocstring, ...]
    documents: ModelFrameJoinDocuments | None
    bare_protocol_classes: tuple[str, ...] = Field(
        description="Protocol classes written without a class docstring."
    )
    decisions_with_protocol_docstring: tuple[str, ...] = Field(
        description="Operations whose stored bodies take the docstring of their "
        "protocol method where they hold none."
    )
    one_name_per_line_imports: tuple[ModelFrameJoinImport, ...] = Field(
        description="Imports written in parentheses, one name per line."
    )


class ModelFrameJoinPart(BaseModel):
    """One top-level class of one member's types or protocol file."""

    model_config = _STRICT

    position: int = Field(ge=0, description="The member's place in the request.")
    path: str
    name: str
    digest: str = Field(description="SHA-256 of the class text, decorators included.")


__all__ = [
    "ModelFrameJoinContractFacts",
    "ModelFrameJoinContractMetadata",
    "ModelFrameJoinDescriptor",
    "ModelFrameJoinDispatch",
    "ModelFrameJoinDocstring",
    "ModelFrameJoinDocuments",
    "ModelFrameJoinImport",
    "ModelFrameJoinKeyOrder",
    "ModelFrameJoinMember",
    "ModelFrameJoinMetadata",
    "ModelFrameJoinPart",
    "ModelNodeFrameJoinRequest",
]
