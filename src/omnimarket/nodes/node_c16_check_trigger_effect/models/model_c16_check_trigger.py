# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed payloads of the C16 check trigger (OMN-26963)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelC16CheckTriggerRequest(BaseModel):
    """What one scheduled tick reads from its unit's environment file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: str = Field(min_length=1, description="Tenant-bearing gateway URL.")
    credential_ref: str = Field(
        min_length=1,
        description="NAME of the variable holding the API key, never a value.",
    )
    terminal_topic: str = Field(
        min_length=1, description="The delegation terminal topic the probe reads."
    )
    runner_identity: str = Field(
        min_length=1, description="Who is verifying; the receipt's verifier field."
    )
    budget_seconds: float = Field(default=240.0, gt=0.0)
    timeout_seconds: float = Field(
        default=300.0, gt=0.0, description="How long the consumer may run the probe."
    )


class ModelC16CheckCommand(BaseModel):
    """The command payload: wire-identical to omnibase_infra ModelC16ReceiptIdentityRequest."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: str
    credential_ref: str
    terminal_topic: str
    runner_identity: str
    budget_seconds: float
    timeout_seconds: float


class ModelC16CheckTriggerResult(BaseModel):
    """What the tick did: the command it sent, or the refusal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    published: bool
    topic: str
    event_id: str = ""
    reason: str = ""


__all__ = [
    "ModelC16CheckCommand",
    "ModelC16CheckTriggerRequest",
    "ModelC16CheckTriggerResult",
]
