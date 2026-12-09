# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, registry row and result of the tools/list handler."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumMcpRegistrationState(StrEnum):
    """Registration states the registry reader reports for a node."""

    PENDING_REGISTRATION = "pending_registration"
    ACCEPTED = "accepted"
    AWAITING_ACK = "awaiting_ack"
    ACK_RECEIVED = "ack_received"
    ACTIVE = "active"
    LIVENESS_EXPIRED = "liveness_expired"
    REJECTED = "rejected"
    ACK_TIMED_OUT = "ack_timed_out"


class EnumMcpAccessClass(StrEnum):
    """What an invocation may do; an unreported class is treated as a write."""

    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


class ModelMcpToolEntry(BaseModel):
    """One exposed operation, the fields of a contract ``mcp.tools`` entry.

    The registry reader builds it from the contract's typed mcp block, so this
    node reads the entry without importing the contract model.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_name: str
    description: str
    timeout_seconds: int = Field(..., gt=0)
    input_model: str
    output_model: str
    command_topic: str
    completed_topic: str
    failed_topic: str
    access_class: EnumMcpAccessClass = EnumMcpAccessClass.WRITE


class ModelMcpRegistryRow(BaseModel):
    """One registered node: its state and its contract's mcp exposure."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_name: str = Field(..., min_length=1)
    state: EnumMcpRegistrationState
    expose: bool = False
    tools: tuple[ModelMcpToolEntry, ...] = ()


class ModelMcpOverlay(BaseModel):
    """Typed overlay of the server; the allow list is default deny."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed_tools: frozenset[str] = Field(default_factory=frozenset)


class ModelMcpGrant(BaseModel):
    """The tools one caller's credential names; it narrows the overlay, never widens it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_names: frozenset[str] = Field(default_factory=frozenset)


class ModelMcpToolsListRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    grant: ModelMcpGrant | None = Field(
        default=None,
        description="The caller's grant; absent, the overlay alone decides (no per-caller narrowing).",
    )
    overlay: ModelMcpOverlay | None = Field(
        default=None,
        description="The overlay of the call; absent, the contract's bootstrap overlay applies.",
    )


class ModelMcpToolListing(BaseModel):
    """One listed tool: the contract's entry plus the node that owns it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_name: str
    node_name: str
    description: str
    timeout_seconds: int
    input_model: str
    output_model: str
    command_topic: str
    completed_topic: str
    failed_topic: str
    access_class: EnumMcpAccessClass = EnumMcpAccessClass.WRITE


class ModelMcpToolsListResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tools: tuple[ModelMcpToolListing, ...] = ()


class ModelMcpRegistryReadRequest(BaseModel):
    """Ask the registry reader for every registration row."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelMcpRegistryRows(BaseModel):
    """Every registration row the registry reader returned."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rows: tuple[ModelMcpRegistryRow, ...] = ()


class ModelMcpToolCallRequest(BaseModel):
    """Ask whether one caller may call one tool, before any command is sent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_name: str = Field(..., min_length=1)
    overlay: ModelMcpOverlay | None = None
    grant: ModelMcpGrant | None = None


class ModelMcpToolCallAdmission(BaseModel):
    """The admitted route: the server node starts the bus dispatch from it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    route: ModelMcpToolListing
