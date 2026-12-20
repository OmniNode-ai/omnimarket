# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Collaborator instruction send tick (OMN-27637): an instruction MSG nobody answered reaches the collaborator directly."""

from omnimarket.nodes.node_collaborator_instruction_send_effect.handlers.handler_collaborator_instruction_send import (
    HandlerCollaboratorInstructionSend,
)


class NodeCollaboratorInstructionSendEffect(HandlerCollaboratorInstructionSend):
    """ONEX entrypoint for one collaborator instruction send tick."""


__all__ = [
    "HandlerCollaboratorInstructionSend",
    "NodeCollaboratorInstructionSendEffect",
]
