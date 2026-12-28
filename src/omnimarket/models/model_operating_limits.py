# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operating limits the ticket closer, the local Done gate, the integration publisher and the lab-checks rollout
read from the settings store (OMN-28340).

No field has a default: a limit comes from its stored record or from nowhere. The closer and the gate do not start
without theirs, and the rollout applies nothing without its own; the integration publisher sends a full copy on every
pass without its own.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelSprintCloserRunLimits(BaseModel):
    """The ``sprint_closer_limits`` record of the settings store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check_timeout_s: int = Field(
        ge=1, description="Seconds one dod_verify check may run."
    )
    verify_timeout_s: int = Field(
        ge=1, description="Seconds one dod_verify process may run."
    )
    ticket_call_timeout_s: float = Field(
        gt=0, description="Seconds one ticket call waits for its answer."
    )
    projection_read_timeout_s: float = Field(
        gt=0, description="Seconds one read of a projection topic may take."
    )
    batch_width: int = Field(ge=1, description="Tickets read at once.")
    run_budget_s: int = Field(
        ge=1, description="Seconds after which a run starts no new ticket."
    )
    unrun_retry_wait_s: int = Field(
        ge=0, description="Seconds before a ticket with unrun checks is read again."
    )
    unrun_max_tries: int = Field(
        ge=1, description="Reads of one ticket's checks in all."
    )
    unrun_write_reserve_s: int = Field(
        ge=0, description="Seconds of the activity limit kept for the ticket's writes."
    )


class ModelDodVerifyGateLimits(BaseModel):
    """The ``dod_verify_gate_limits`` record of the settings store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_read_bound_s: float = Field(
        gt=0, description="Seconds the ticket read phase may take."
    )
    clone_freshness_bound_s: float = Field(
        gt=0, description="Seconds the clone freshness phase may take."
    )
    item_bound_s: float = Field(gt=0, description="Seconds one evidence item may take.")


class ModelIntegrationPublishLimits(BaseModel):
    """The ``integration_publish_limits`` record of the settings store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    full_copy_interval_s: int = Field(
        ge=1,
        description="Seconds after a full copy of the integration projection from which a pass sends the next one.",
    )


class ModelLabChecksRolloutLimits(BaseModel):
    """The ``lab_checks_rollout_limits`` record of the settings store (OMN-28166)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_seconds: int = Field(
        ge=1,
        description="Seconds all commands of one run share; below the unit's run_timeout_s.",
    )


__all__ = [
    "ModelDodVerifyGateLimits",
    "ModelIntegrationPublishLimits",
    "ModelLabChecksRolloutLimits",
    "ModelSprintCloserRunLimits",
]
