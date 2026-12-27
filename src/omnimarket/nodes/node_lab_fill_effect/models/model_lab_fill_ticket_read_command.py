# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``ticket_read_command`` block of this node's contract.yaml (OMN-19998); no value is written in code.

The host that runs the scheduled fill holds no tracker key. Its step environment holds the ticket read command in the
variable the block names. The command answers a workflow state's name, not its type, so the closed names are declared.
"""

from __future__ import annotations

from importlib import resources

import yaml
from pydantic import BaseModel, ConfigDict, Field


class ModelLabFillTicketReadCommand(BaseModel):
    """Where the command comes from, the bound of one read, and the state type of each closed state name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command_env: str = Field(min_length=1)
    timeout_seconds: int = Field(ge=1)
    closed_state_types: dict[str, str] = Field(min_length=1)


def load_ticket_read_command() -> ModelLabFillTicketReadCommand:
    """The declared block; a contract without it refuses by name."""
    text = (
        resources.files("omnimarket.nodes.node_lab_fill_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    block = (yaml.safe_load(text) or {}).get("ticket_read_command")
    if not isinstance(block, dict):
        raise ValueError(
            "node_lab_fill_effect contract.yaml has no ticket_read_command block"
        )
    return ModelLabFillTicketReadCommand.model_validate(block)
