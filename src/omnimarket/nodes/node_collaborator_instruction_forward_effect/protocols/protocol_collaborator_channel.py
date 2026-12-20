# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The port the instruction goes out through."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from omnimarket.nodes.node_collaborator_instruction_forward_effect.models.model_collaborator_instruction import (
    ModelCollaboratorInstruction,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)


class ProtocolSettingsReader(Protocol):
    """Reads one settings-store value by its key name; None when the store holds none."""

    def read(self, key_name: str) -> str | None: ...


class ChannelSendError(RuntimeError):
    """The channel refused or could not be reached; the message names why. Never read as a sent instruction."""


class ProtocolCollaboratorChannel(Protocol):
    def send(self, instruction: ModelCollaboratorInstruction) -> None:
        """Deliver the instruction; raises ChannelSendError when it was not delivered."""
        ...


@dataclass(frozen=True)
class ForwardPorts:
    """The three ports one pass uses: where instructions and answers are read, where the send row is written, and the channel."""

    source: ProtocolLedgerRowSource
    appender: ProtocolReadingAppender
    channel: ProtocolCollaboratorChannel


__all__: list[str] = [
    "ChannelSendError",
    "ForwardPorts",
    "ProtocolCollaboratorChannel",
    "ProtocolSettingsReader",
]
