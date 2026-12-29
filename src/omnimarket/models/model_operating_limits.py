# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operating limits the ticket closer, the local Done gate and the integration publisher read from the settings
store (OMN-28340).

No field has a default: a limit comes from its stored record or from nowhere. The closer and the gate do not start
without theirs; the integration publisher sends a full copy on every pass without its own.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

LANE_GUARD_MEMORY_RECORD = "lane_guard_memory_limits"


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


class ModelLaneGuardHostMemory(BaseModel):
    """One host's lane limits: memory in bytes, processor share in percent (OMN-20199)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    default_mem_bytes: int = Field(
        ge=64 * 1024**2, description="Memory limit of a lane that asks for none."
    )
    max_mem_bytes: int = Field(
        ge=64 * 1024**2, description="Largest memory limit a lane may ask for."
    )
    hostnames: tuple[str, ...] = Field(
        description="Names the host calls itself, where they differ from its key."
    )
    cpu_pct: int | None = Field(
        default=None,
        ge=10,
        description="Processor share of one lane, 100 per processor; a lane start on a row without it is refused.",
    )

    @model_validator(mode="after")
    def _default_within_ceiling(self) -> ModelLaneGuardHostMemory:
        if self.default_mem_bytes > self.max_mem_bytes:
            raise ValueError("default_mem_bytes is over max_mem_bytes")
        return self


class ModelLaneGuardMemoryLimits(BaseModel):
    """The ``lane_guard_memory_limits`` record of the settings store: one row per host."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: dict[str, ModelLaneGuardHostMemory]

    def for_host(self, name: str) -> ModelLaneGuardHostMemory | None:
        """The row whose key or ``hostnames`` holds ``name``, in full or without its domain."""
        names = (name, name.split(".", 1)[0])
        for wanted in names:
            if row := self.hosts.get(wanted):
                return row
        for row in self.hosts.values():
            if set(names) & set(row.hostnames):
                return row
        return None


__all__ = [
    "LANE_GUARD_MEMORY_RECORD",
    "ModelDodVerifyGateLimits",
    "ModelIntegrationPublishLimits",
    "ModelLaneGuardHostMemory",
    "ModelLaneGuardMemoryLimits",
    "ModelSprintCloserRunLimits",
]
