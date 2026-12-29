# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command that asks for one delegation run to stop (OMN-28711)."""

from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelDelegationCancelRequest(BaseModel):
    """Stop the run ``correlation_id``: the caller no longer wants its answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(..., description="The run to stop.")
    tenant_id: str | None = Field(
        default=None, description="The verified tenant of the caller who stopped it."
    )
