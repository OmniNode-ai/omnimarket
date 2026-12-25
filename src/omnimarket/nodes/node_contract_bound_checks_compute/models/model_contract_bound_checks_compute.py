# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_contract_bound_checks_compute."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelContractBoundChecksComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    before: list[dict[str, object]]
    after: list[dict[str, object]]


class ModelContractBoundChecksComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bound_checks: int = Field(ge=0)
    items: list[str]
