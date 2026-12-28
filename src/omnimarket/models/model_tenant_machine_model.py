# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A model served by one of a tenant's own connected machines."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

# The route a delegation answered by the tenant's own machine carries, on the wire and in its receipt.
OWN_MACHINE_ROUTE = "own-machine"

# What opens the sentence routing appends to a decision's rationale when the tenant's machine was away.
OWN_MACHINE_AWAY_MARKER = " Own machine away: "

# Quality rule scored when the tenant's own machine was away and another model answered.
OWN_MACHINE_AWAY_RULE = "own_machine_away"


class ModelTenantMachineModel(BaseModel):
    """Which machine, by the name it attached with, and which of the models it serves."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    runtime_id: str = Field(min_length=1)
    model: str = Field(min_length=1)


__all__ = [
    "OWN_MACHINE_AWAY_MARKER",
    "OWN_MACHINE_AWAY_RULE",
    "OWN_MACHINE_ROUTE",
    "ModelTenantMachineModel",
]
