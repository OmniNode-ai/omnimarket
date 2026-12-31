# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operating limits the ticket closer, the local Done gate, the integration publisher and the long running landing
passes read from the settings store (OMN-28340).

No field has a default: a limit comes from its stored record or from nowhere. The closer and the gate do not start
without theirs, and the landing passes run nothing without theirs (OMN-28101); the integration publisher sends a full copy on every pass without its own, and the verifier without its
per-check record keeps the ceiling the record replaces (OMN-25856).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator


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


class ModelDodVerifyCheckLimits(BaseModel):
    """The ``dod_verify_check_limits`` record of the settings store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check_timeout_s: int = Field(
        ge=1, description="Seconds one dod_verify check command may run."
    )


class ModelLandingRepeatLimits(BaseModel):
    """The settings store record the contract's ``repeat.limits_record`` names. No key has a default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    slot_interval_seconds: int = Field(ge=1, description="The time between two slots.")
    slot_offset_seconds: int = Field(
        ge=0,
        description="Where a slot starts inside its interval, counted from the Unix epoch.",
    )
    watcher_facts_limit_seconds: int = Field(
        ge=1,
        description="How long the watcher facts pass may run, from the start of its program.",
    )
    snapshot_limit_seconds: int = Field(
        ge=1,
        description="How long the snapshot pass may run, from the start of its program.",
    )
    stop_grace_seconds: int = Field(
        ge=1,
        description="How long a pass told to stop may take before it is killed.",
    )

    @model_validator(mode="after")
    def _offset_inside_the_interval(self) -> ModelLandingRepeatLimits:
        if self.slot_offset_seconds >= self.slot_interval_seconds:
            raise ValueError("slot_offset_seconds must be below slot_interval_seconds")
        return self


class ModelCheckCeilingRequest(BaseModel):
    """What the stored per-check ceiling replaces, when the store gives one (OMN-25856)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    replaced_s: float = Field(description="Seconds that stand with no stored record.")
    replaced_by: str = Field(description="The name of the value that stands.")


class ModelCheckCeiling(BaseModel):
    """The seconds one check command may run, and what raises them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    seconds: float
    raise_with: str


class ModelIntegrationPublishLimits(BaseModel):
    """The ``integration_publish_limits`` record of the settings store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    full_copy_interval_s: int = Field(
        ge=1,
        description="Seconds after a full copy of the integration projection from which a pass sends the next one.",
    )


__all__ = [
    "ModelCheckCeiling",
    "ModelCheckCeilingRequest",
    "ModelDodVerifyCheckLimits",
    "ModelDodVerifyGateLimits",
    "ModelIntegrationPublishLimits",
    "ModelSprintCloserRunLimits",
]
