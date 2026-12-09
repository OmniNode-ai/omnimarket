# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed payloads of the C15 check trigger (OMN-26963)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelC15CheckTriggerRequest(BaseModel):
    """What one scheduled tick reads from its unit's environment file.

    Every DSN field names the variable that holds the DSN (never a value). The endpoints and DSN variable names come from the
    deployment's settings, never from this repository.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    probe_url: str = Field(
        min_length=1, description="Required by the unit's environment file."
    )
    tenant: str = Field(
        min_length=1, description="Required by the unit's environment file."
    )
    task_type: str = Field(
        default="", description="Empty leaves the flag off the skill command."
    )
    budget_ms: int = Field(
        default=0, ge=0, description="Zero leaves the flag off the skill command."
    )
    terminal_bootstrap_servers: str = Field(
        default="", description="Empty leaves the flag off the skill command."
    )
    quarantine_bootstrap_servers: str = Field(
        default="", description="Empty leaves the flag off the skill command."
    )
    projection_dsn_env: str = Field(
        default="", description="Empty leaves the flag off the skill command."
    )
    ledger_dsn_env: str = Field(
        default="", description="Empty leaves the flag off the skill command."
    )
    expected_ledger_hops: str = Field(
        default="", description="Empty leaves the flag off the skill command."
    )
    deploy_agent_url: str = Field(
        default="", description="Empty leaves the flag off the skill command."
    )
    deploy_wait_seconds: int = Field(
        default=0, ge=0, description="Zero leaves the flag off the skill command."
    )
    timeout_seconds: float = Field(
        default=900.0, gt=0.0, description="How long the consumer may run the canary."
    )


class ModelC15CheckCommand(BaseModel):
    """The command payload: the fields of omnibase_infra ModelChainCanaryCheckRequest this node sets.

    The consumer's replay_path keeps the consumer's default, so the consumer runs the canary live.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    probe_url: str
    tenant: str
    task_type: str
    budget_ms: int
    terminal_bootstrap_servers: str
    quarantine_bootstrap_servers: str
    projection_dsn_env: str
    ledger_dsn_env: str
    expected_ledger_hops: str
    deploy_agent_url: str
    deploy_wait_seconds: int
    timeout_seconds: float


class ModelC15CheckTriggerResult(BaseModel):
    """What the tick did: the command it sent, or the refusal."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    published: bool
    topic: str
    event_id: str = ""
    reason: str = ""


__all__ = [
    "ModelC15CheckCommand",
    "ModelC15CheckTriggerRequest",
    "ModelC15CheckTriggerResult",
]
