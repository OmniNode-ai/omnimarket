# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed payloads of the C12 check trigger (OMN-26963)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelC12CheckTriggerRequest(BaseModel):
    """What one scheduled tick reads from its unit's environment file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    container: str = Field(
        min_length=1,
        description="The deployed container whose catalogue the probe reads.",
    )
    observe_timeout_seconds: float = Field(
        default=60.0, gt=0.0, description="Seconds one probe request may take."
    )
    timeout_seconds: float = Field(
        default=300.0, gt=0.0, description="How long the consumer may run the probe."
    )


class ModelC12CheckCommand(BaseModel):
    """The command payload: the fields of omnibase_infra ModelC12ProviderCatalogueRequest this node sets.

    The consumer's probe_script, replay_path, docker_bin and record_path keep the consumer's defaults.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    container: str
    observe_timeout_seconds: float
    timeout_seconds: float


class ModelC12CheckTriggerResult(BaseModel):
    """What the tick did: the command it sent, or the refusal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    published: bool
    topic: str
    event_id: str = ""
    reason: str = ""


__all__ = [
    "ModelC12CheckCommand",
    "ModelC12CheckTriggerRequest",
    "ModelC12CheckTriggerResult",
]
