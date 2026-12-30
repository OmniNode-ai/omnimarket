# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing bus tick's overlay: the scope, the lane, the bounds and the lease kind, none in code (OMN-19998).

Found at ``<root>/node_pr_landing_bus_tick_effect/overlay.yaml`` under ``ONEX_SKILL_OVERLAY_ROOTS``.
The topics are the contract's; everything a deployment chooses is here, and an absent key refuses the load.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.landing_bus_tick import SCOPE_PATTERN
from omnimarket.models.lease_receipt.enum_lease import (
    EnumLeaseOperation,
    EnumLeaseReleaseRule,
)
from omnimarket.models.lease_receipt.model_lease_overlay import ModelLeaseKindConfig

OVERLAY_ID = "node_pr_landing_bus_tick_effect"


class EnumBusTickBackend(StrEnum):
    INMEMORY = "inmemory"
    REDPANDA = "redpanda"


class ModelBusTickLeaseOverlay(BaseModel):
    """The tick's lease: one kind of the lease reducer, released by expiry so a dead host's tick is retaken."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str = Field(..., min_length=1)
    caller: str = Field(..., min_length=1)
    ttl_seconds: int = Field(..., ge=1)
    tail_records: int = Field(..., ge=2)
    config: ModelLeaseKindConfig

    @model_validator(mode="after")
    def _retakeable(self) -> ModelBusTickLeaseOverlay:
        if self.config.release_rule is not EnumLeaseReleaseRule.EXPIRY:
            raise ValueError(
                "lease.config.release_rule must be expiry: a tick whose host died is retaken after its deadline"
            )
        needed = {EnumLeaseOperation.ACQUIRE, EnumLeaseOperation.RELEASE}
        if not needed <= set(self.config.operations_enabled):
            raise ValueError(
                "lease.config.operations_enabled must hold acquire and release"
            )
        if self.caller not in self.config.admitted_callers:
            raise ValueError("lease.caller is not in lease.config.admitted_callers")
        if self.ttl_seconds > self.config.max_ttl_seconds:
            raise ValueError("lease.ttl_seconds is above lease.config.max_ttl_seconds")
        return self


class ModelBusTickDraftStepsOverlay(BaseModel):
    """Where this host's pass hands an accepted draft's planned steps (OMN-27838).

    Paths take ``~``. ``lab_root`` holds the lab prover's state (``state.json``, which the
    snapshot step's ``controller_lab_state_path`` names) and its job directories. ``prover_argv`` is the prover
    program; the pass appends ``--job-dir <dir>``. The pass runs as a systemd unit, which ends every process of its
    control group, so on such a host the argv starts the prover in a scope of its own.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    repos_root: str = Field(..., min_length=1)
    lab_root: str = Field(..., min_length=1)
    lab_repos: tuple[str, ...] = Field(..., min_length=1)
    prover_argv: tuple[str, ...] = Field(..., min_length=1)
    ledger_path: str = Field(..., min_length=1)
    # how long an overdue prover has after SIGTERM before SIGKILL
    kill_wait_seconds: float = Field(..., ge=0)


class ModelBusTickOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: EnumBusTickBackend
    scope: str = Field(..., pattern=SCOPE_PATTERN)
    act_enabled: bool
    fair_share: bool
    # the variable that holds this host's name; a host without one serves nothing
    host_env: str = Field(..., min_length=1)
    bus_lane: str | None = None
    workspace_root: str | None = None
    bootstrap_servers: str | None = None
    read_timeout_seconds: float = Field(..., gt=0)
    # a facts record older than this is not decided from
    facts_max_age_seconds: int = Field(..., ge=1)
    facts_tail_records: int = Field(..., ge=1)
    # when set, only facts records whose provenance holds this text are this scope's facts
    facts_provenance: str | None = None
    state_tail_records: int = Field(..., ge=2)
    # below the broker's payload limit: a larger state is never offered to the broker
    state_max_bytes: int = Field(..., ge=1)
    request_max_age_seconds: int = Field(..., ge=1)
    request_tail_records: int = Field(..., ge=1)
    lease: ModelBusTickLeaseOverlay
    # absent: the pass hands no draft step over
    draft_steps: ModelBusTickDraftStepsOverlay | None = None

    @model_validator(mode="after")
    def _broker_named(self) -> ModelBusTickOverlay:
        if self.backend is EnumBusTickBackend.REDPANDA and not (
            self.bus_lane or self.bootstrap_servers
        ):
            raise ValueError("backend redpanda needs bus_lane or bootstrap_servers")
        if self.request_max_age_seconds <= self.lease.ttl_seconds:
            raise ValueError(
                "request_max_age_seconds must be above lease.ttl_seconds: a request whose "
                "host died is retaken only after the lease's deadline"
            )
        return self


__all__: list[str] = [
    "OVERLAY_ID",
    "EnumBusTickBackend",
    "ModelBusTickDraftStepsOverlay",
    "ModelBusTickLeaseOverlay",
    "ModelBusTickOverlay",
]
