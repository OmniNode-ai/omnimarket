# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_contract_bound_checks_compute."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelContractBoundChecksRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    before: list[dict[str, object]]
    after: list[dict[str, object]]


class ModelContractBoundChecksResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bound_checks: int
    items: list[str]


class ModelContractBoundChecksInput(BaseModel):
    """The two versions of a ticket contract as text; empty when the file did not exist."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    before_text: str
    after_text: str
