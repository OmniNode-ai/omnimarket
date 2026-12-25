# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command and the result of the delegation-health read (OMN-23552)."""

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_delegation_health_compute.models.model_delegation_health import (
    ModelDelegationHealthRequest,
)


class ModelDelegationHealthReadCommand(BaseModel):
    """Read the counts now. ``lanes_running`` is the caller's ledger reading; the database holds none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    lanes_running: int = Field(default=0, ge=0)


class ModelDelegationHealthReadResult(BaseModel):
    """The counts as the request the compute judges, with the database's own clock."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    request: ModelDelegationHealthRequest
    db_now: str = ""
    newest_row: str = ""
