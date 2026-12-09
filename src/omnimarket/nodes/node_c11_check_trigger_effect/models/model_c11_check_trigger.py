# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed payloads of the C11 check trigger (OMN-26963)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelC11CheckTriggerRequest(BaseModel):
    """What one scheduled tick reads from its unit's environment file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: str = Field(min_length=1, description="Tenant-bearing gateway URL.")
    credential_ref: str = Field(
        min_length=1,
        description="NAME of the variable holding the API key, never a value.",
    )
    other_tenant_slug: str = Field(
        min_length=1, description="The other tenant the probe expects to be refused."
    )
    request_timeout_seconds: float = Field(
        default=30.0, gt=0.0, description="Seconds one probe request may take."
    )
    timeout_seconds: float = Field(
        default=300.0, gt=0.0, description="How long the consumer may run the probe."
    )


class ModelC11CheckCommand(BaseModel):
    """The command payload: the fields of omnibase_infra ModelC11NegativePathsRequest this node sets.

    The consumer's probe_script, replay_path and record_path keep the consumer's defaults.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: str
    credential_ref: str
    other_tenant_slug: str
    request_timeout_seconds: float
    timeout_seconds: float


class ModelC11CheckTriggerResult(BaseModel):
    """What the tick did: the command it sent, or the refusal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    published: bool
    topic: str
    event_id: str = ""
    reason: str = ""


__all__ = [
    "ModelC11CheckCommand",
    "ModelC11CheckTriggerRequest",
    "ModelC11CheckTriggerResult",
]
