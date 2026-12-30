# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_contract_bound_checks_compute."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelContractBoundChecksComputeBeforeChecksRow(BaseModel):
    """One row of a declared list."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    check_type: str
    check_value: str


class ModelContractBoundChecksComputeBeforeRow(BaseModel):
    """One row of a declared list."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    id: str
    binds_ac: list[str] | None = None
    execution_scope: str | None = None
    checks: list[ModelContractBoundChecksComputeBeforeChecksRow]


class ModelContractBoundChecksComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    before: list[ModelContractBoundChecksComputeBeforeRow]
    after: list[ModelContractBoundChecksComputeBeforeRow]


class ModelContractBoundChecksComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bound_checks: int = Field(ge=0)
    items: list[str]
