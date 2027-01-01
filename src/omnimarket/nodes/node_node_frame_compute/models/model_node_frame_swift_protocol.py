# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request and answer of the operation that writes a contract's protocol in Swift, and the part of a contract it reads."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_node_frame_compute.models.model_node_frame_compute import (
    ModelFrameRefusal,
)

_STRICT = ConfigDict(frozen=True, extra="forbid")
# A contract holds more than a phone needs. Every other key at the top is named in the answer as not carried.
_PART = ConfigDict(frozen=True, extra="ignore", strict=True)


class ModelSwiftContractVersion(BaseModel):
    """The version of a contract. Only the major one stands in a Swift name."""

    model_config = _PART

    major: int = Field(ge=0, le=2**63 - 1)  # what a Swift Int holds


class ModelSwiftContractOperation(BaseModel):
    """One operation with the full names of its two models. Its handler is written in Swift and not named here."""

    model_config = _PART

    operation: str = Field(min_length=1)
    input_model: str = Field(min_length=1)
    output_model: str = Field(min_length=1)


class ModelSwiftContractRouting(BaseModel):
    """The operations of a contract."""

    model_config = _PART

    handlers: tuple[ModelSwiftContractOperation, ...]


class ModelSwiftContractBus(BaseModel):
    """The topics a contract reads and writes."""

    model_config = _PART

    subscribe_topics: tuple[str, ...]
    publish_topics: tuple[str, ...]


class ModelSwiftContract(BaseModel):
    """What the phone's runtime needs from a contract."""

    model_config = _PART

    name: str = Field(min_length=1)
    contract_version: ModelSwiftContractVersion
    node_type: str
    handler_routing: ModelSwiftContractRouting
    event_bus: ModelSwiftContractBus
    terminal_event: str = Field(min_length=1)


class ModelNodeFrameSwiftProtocolRequest(BaseModel):
    """The contract's text, the text of the module that holds its models, and that module's name in the contract."""

    model_config = _STRICT

    contract_source: str = Field(min_length=1)
    models_source: str = Field(min_length=1)
    models_module: str = Field(min_length=1)


class ModelNodeFrameSwiftProtocolResult(BaseModel):
    """The Swift types, the protocol with its descriptor, the wire manifest and its digest, or the refusal and no text."""

    model_config = _STRICT

    types_source: str = ""
    protocol_source: str = ""
    wire_manifest: str = ""
    shape: str = ""
    not_carried: tuple[str, ...] = ()
    refusals: tuple[ModelFrameRefusal, ...] = ()
