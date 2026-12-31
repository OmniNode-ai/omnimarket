# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared facts of a written node's contract.yaml and metadata.yaml."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

_STRICT = ConfigDict(frozen=True, extra="forbid")


class ModelFrameLayoutVersion(BaseModel):
    """A version of three numbers."""

    model_config = _STRICT

    major: int
    minor: int
    patch: int


class ModelFrameLayoutDescriptor(BaseModel):
    """The contract's descriptor block."""

    model_config = _STRICT

    node_archetype: str
    purity: str
    idempotent: bool
    runtime_profiles: tuple[str, ...]


class ModelFrameLayoutOnDemand(BaseModel):
    """The command that starts the node by hand."""

    model_config = _STRICT

    command: str
    owner: str


class ModelFrameLayoutDispatch(BaseModel):
    """The contract's runtime_dispatch block."""

    model_config = _STRICT

    addressable: bool
    invocation_mode: str
    reason: str
    external_trigger: str
    on_demand: ModelFrameLayoutOnDemand


class ModelFrameLayoutEventBus(BaseModel):
    """The contract's topics."""

    model_config = _STRICT

    subscribe_topics: tuple[str, ...]
    publish_topics: tuple[str, ...]


class ModelFrameLayoutReplay(BaseModel):
    """The contract's replay block."""

    model_config = _STRICT

    deterministic: bool


class ModelFrameLayoutContractMetadata(BaseModel):
    """The contract's metadata block."""

    model_config = _STRICT

    description: str
    author: str
    license: str
    created: str
    transport_type: str
    tags: tuple[str, ...]


class ModelFrameLayoutContractFacts(BaseModel):
    """Every contract value that neither the frame nor one operation supplies."""

    model_config = _STRICT

    lifecycle: str
    node_type: str
    contract_version: ModelFrameLayoutVersion
    node_version: ModelFrameLayoutVersion
    description: str
    input_description: str
    output_description: str
    routing_strategy: str
    descriptor: ModelFrameLayoutDescriptor
    runtime_dispatch: ModelFrameLayoutDispatch
    event_bus: ModelFrameLayoutEventBus
    replay: ModelFrameLayoutReplay
    metadata: ModelFrameLayoutContractMetadata


class ModelFrameLayoutContract(ModelFrameLayoutContractFacts):
    """The contract facts of a node with one operation."""

    operation: str


class ModelFrameLayoutRoute(BaseModel):
    """One routed operation with its handler and its input and output models."""

    model_config = _STRICT

    operation: str
    handler_class: str
    handler_module: str
    request_name: str
    request_module: str
    result_name: str
    result_module: str


class ModelFrameLayoutCapabilities(BaseModel):
    """The metadata's capabilities block."""

    model_config = _STRICT

    standalone: bool
    full_runtime: bool
    requires_network: bool
    requires_repo: bool
    requires_secrets: bool
    requires_docker: bool
    side_effect_class: str


class ModelFrameLayoutMetadata(BaseModel):
    """Every metadata.yaml value that is not read from the frame."""

    model_config = _STRICT

    version: str
    description: str
    omnibase_core_compat: str
    capabilities: ModelFrameLayoutCapabilities
    dependencies: tuple[str, ...]
    authors: tuple[str, ...]
    license: str
    tags: tuple[str, ...]
    pack: str
    display_name: str
    node_role: str


class ModelFrameLayoutDocuments(BaseModel):
    """The comment lines and the values of the two documents."""

    model_config = _STRICT

    header: tuple[str, ...]
    contract: ModelFrameLayoutContract
    metadata: ModelFrameLayoutMetadata


__all__ = ["ModelFrameLayoutDocuments"]
