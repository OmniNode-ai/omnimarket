# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The facts and namings of the first naming rule, shared by its node and the report that asks it."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict


class ModelNamingFacts(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    claim_names_it: bool
    claimed_at: AwareDatetime
    handed_at: AwareDatetime | None
    end_names_it: bool
    ended_at: AwareDatetime | None


class ModelNaming(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    instant: AwareDatetime


class ModelFirstNamingOwnerComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    facts: tuple[ModelNamingFacts, ...]
