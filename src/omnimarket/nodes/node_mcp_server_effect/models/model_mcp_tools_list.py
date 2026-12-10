# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, registry row and result of the tools/list handler."""

from __future__ import annotations

from enum import StrEnum

from omnibase_core.enums.enum_mcp_tool_access_class import EnumMcpToolAccessClass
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


# The access classes of a tool are the shared core enum; dev-era callers use this name.
EnumMcpAccessClass = EnumMcpToolAccessClass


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
    access_class: EnumMcpToolAccessClass | None = Field(
        default=None,
        description="Lenient on decode: a legacy entry carries none and is never listed.",
    )


class ModelMcpRegistryRow(BaseModel):
    """One registered node: its state and its contract's mcp exposure."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node_name: str = Field(..., min_length=1)
    state: EnumMcpRegistrationState
    expose: bool = False
    tools: tuple[ModelMcpToolEntry, ...] = ()
    withdrawn: bool = Field(
        default=False, description="Withdrawn by its announcer's roster commit."
    )
    generation: int | None = Field(
        default=None, ge=1, description="Announcer generation stamped on the row."
    )
    committed_generation: int = Field(
        default=0, ge=0, description="The announcer's highest committed generation."
    )
    sealed_roster: frozenset[str] = Field(
        default_factory=frozenset,
        description="Node names of the announcer's committed roster.",
    )

    @property
    def is_current(self) -> bool:
        """The full listing predicate: ACTIVE, not withdrawn, mcp-enabled, committed, sealed.

        An unstamped row counts as committed only before its announcer's first commit;
        a stamped row of an announcer with nothing committed is staged, not current.
        """
        if self.withdrawn or self.state is not EnumMcpRegistrationState.ACTIVE:
            return False
        if not self.expose:
            return False
        if self.committed_generation == 0:
            return self.generation is None
        return (
            self.generation == self.committed_generation
            and self.node_name in self.sealed_roster
        )


class ModelMcpOverlay(BaseModel):
    """Typed overlay of the server; the allow list is default deny."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed_tools: frozenset[str] = Field(default_factory=frozenset)


class ModelMcpGrant(BaseModel):
    """The tools one caller's credential names; it narrows the overlay, never widens it.

    No grant (a credential with ``tool_names`` unset) lists the read tools only."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_names: frozenset[str] = Field(default_factory=frozenset)
    # A write or destructive tool is listed and admitted only when this names it.


class ModelMcpToolsListRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    grant: ModelMcpGrant | None = Field(
        default=None,
        description="The caller's grant; absent, the caller sees the read tools the overlay allows.",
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
    access_class: EnumMcpToolAccessClass = EnumMcpToolAccessClass.WRITE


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
