# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed operating limits read from the settings store (OMN-28340).

No field has a default: a limit comes from its stored record or from nowhere. The closer and the gate do not start
without theirs; the integration publisher sends a full copy on every pass without its own, and the verifier without its
per-check record keeps the ceiling the record replaces (OMN-25856).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelFillPodLimits(BaseModel):
    """The fill pod's resident runner budget in the ``fill_pod_limits`` record."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    runner_mib: int = Field(
        gt=0, description="Private memory per placement runner in MiB."
    )
    reserve_mib: int = Field(
        ge=0, description="MiB reserved for the pass and its floor step."
    )
    max_runners: int = Field(
        gt=0, description="Runners the pod can hold across all placement waves."
    )


class ModelScmRerunRequestLimits(BaseModel):
    """The ``scm_rerun_request_limits`` record of the settings store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    timeout_s: float = Field(
        gt=0,
        strict=True,
        allow_inf_nan=False,
        description="Seconds to wait for the landing workflow to answer a rerun request.",
    )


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
    "ModelFillPodLimits",
    "ModelIntegrationPublishLimits",
    "ModelScmRerunRequestLimits",
    "ModelSprintCloserRunLimits",
]
