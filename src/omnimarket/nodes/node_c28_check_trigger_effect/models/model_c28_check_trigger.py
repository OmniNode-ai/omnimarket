# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed payloads of the C28 check trigger (OMN-26963)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelC28CheckTriggerRequest(BaseModel):
    """What one scheduled tick reads from its unit's environment file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    compose_project: str = Field(
        min_length=1, description="The compose project of the lane the probe reads."
    )
    base_url: str = Field(
        min_length=1, description="The lane's runtime URL the probe reads."
    )
    timeout_seconds: float = Field(
        default=300.0, gt=0.0, description="How long the consumer may run the probe."
    )


class ModelC28CheckCommand(BaseModel):
    """The command payload: the fields of omnibase_infra ModelC28ConsumerFlowRequest this node sets.

    The consumer's probe_script, replay_path, docker_bin and record_path keep the consumer's defaults.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    compose_project: str
    base_url: str
    timeout_seconds: float


class ModelC28CheckTriggerResult(BaseModel):
    """What the tick did: the command it sent, or the refusal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    published: bool
    topic: str
    event_id: str = ""
    reason: str = ""


__all__ = [
    "ModelC28CheckCommand",
    "ModelC28CheckTriggerRequest",
    "ModelC28CheckTriggerResult",
]
