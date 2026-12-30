# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_collaborator_instruction_forward_effect (OMN-27769): what it forwards, when, to whom and how.

No key has a default. A missing key refuses the load and names it, so the node never runs on a value held in code.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleDeclaration,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import (
    ModelCommandLedgerReadRoute,
    ModelFileLedgerReadRoute,
    ModelLedgerAppendRoute,
)


class ModelCollaboratorChannelRoute(BaseModel):
    """The channel the instruction goes out on: a command named by the environment variable that holds it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command_env: str = Field(min_length=1)
    timeout_seconds: int = Field(ge=1)


class ModelCollaboratorForwardOverlay(ModelScheduleDeclaration):
    """Cadence, the instruction kind and window, the collaborator and channel, and where the ledger is read and written."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    instruction_row_type: str = Field(min_length=1)
    #: The row cell that names the kind of an instruction row, and the value that marks a collaborator instruction.
    instruction_kind_cell: str = Field(min_length=1)
    instruction_kind: str = Field(min_length=1)
    #: Seconds an instruction may stay without an operator answer before it goes to the collaborator.
    window_seconds: int = Field(ge=1)
    #: Instructions older than this are not forwarded: a long-dead row is never sent late.
    lookback_seconds: int = Field(ge=1)
    #: A row of one of these types, from one of these lanes, whose re cell names the instruction, answers it.
    answer_row_types: tuple[str, ...] = Field(min_length=1)
    answer_from: tuple[str, ...] = Field(min_length=1)
    collaborator: str = Field(min_length=1)
    channel: str = Field(min_length=1)
    channel_route: ModelCollaboratorChannelRoute
    #: The lane the sent row is written under, and the row type of it.
    sent_lane: str = Field(min_length=1)
    sent_row_type: str = Field(min_length=1)
    ledger_read: Annotated[
        ModelFileLedgerReadRoute | ModelCommandLedgerReadRoute,
        Field(discriminator="route"),
    ]
    ledger_append: ModelLedgerAppendRoute


__all__: list[str] = [
    "ModelCollaboratorChannelRoute",
    "ModelCollaboratorForwardOverlay",
]
