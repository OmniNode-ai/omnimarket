# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed operating limits read from the settings store (OMN-28340).

No field has a default: a limit comes from its stored record or from nowhere. The closer and the gate do not start
without theirs; the integration publisher sends a full copy on every pass without its own, and the verifier without its
per-check record keeps the ceiling the record replaces (OMN-25856).
"""

from __future__ import annotations

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    field_validator,
)

from omnimarket.models.model_delegated_code_edit import CheckDuration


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


# Timeouts must be finite. In particular, a boolean is not a duration.
_COMMAND_CONFIG = ConfigDict(
    frozen=True, extra="forbid", strict=True, allow_inf_nan=False
)


class ModelScmCommandLimits(BaseModel):
    """The ``scm_command_limits`` record of the settings store."""

    model_config = _COMMAND_CONFIG

    read_s: PositiveFloat
    write_s: PositiveFloat
    duplicate_check_s: PositiveFloat
    git_credential_s: PositiveFloat
    git_s: PositiveInt
    ls_remote_s: PositiveInt


class ModelTicketCommandLimits(BaseModel):
    """The ``ticket_command_limits`` record of the settings store."""

    model_config = _COMMAND_CONFIG

    create_s: PositiveFloat
    read_s: PositiveFloat
    read_batch_s: PositiveFloat
    read_first_text_s: PositiveFloat
    comment_s: PositiveFloat
    transition_s: PositiveFloat
    append_criteria_s: PositiveFloat
    replace_criterion_s: PositiveFloat
    remove_criterion_s: PositiveFloat
    search_s: PositiveFloat
    list_comments_s: PositiveFloat


class ModelCommandTimeoutRequest(BaseModel):
    """A command with one timeout and an optional per-invocation override."""

    model_config = _COMMAND_CONFIG

    record: str
    timeout_s: PositiveFloat | None = None


class ModelCommandTimeout(BaseModel):
    """A command deadline in seconds."""

    model_config = _COMMAND_CONFIG

    timeout_s: PositiveFloat


class ModelWorkLedgerCommandLimits(BaseModel):
    """The ``work_ledger_command_limits`` record of the settings store."""

    model_config = _COMMAND_CONFIG

    append_s: PositiveFloat
    runtime_append_s: PositiveFloat
    replay_s: PositiveFloat
    handoff_wait_s: NonNegativeFloat
    handoff_settle_s: NonNegativeFloat


class ModelPrStateCommandLimits(BaseModel):
    """The ``pr_state_command_limits`` record of the settings store."""

    model_config = _COMMAND_CONFIG

    request_s: PositiveFloat
    wait_s: PositiveFloat


class ModelLabWorkCommandLimits(BaseModel):
    """The ``lab_work_command_limits`` record of the settings store."""

    model_config = _COMMAND_CONFIG

    timeout_s: PositiveInt
    wait_slack_s: NonNegativeInt
    window_s: PositiveFloat

    @field_validator("timeout_s")
    @classmethod
    def within_unit_limit(cls, value: int) -> int:
        # The lab node imports the bus, which consumes these records.
        from omnimarket.models.model_lab_work_unit import MAX_TIMEOUT_SECONDS

        if value > MAX_TIMEOUT_SECONDS:
            raise ValueError("exceeds the lab work unit limit")
        return value


class ModelTestLoopCommandLimits(BaseModel):
    """The ``test_loop_command_limits`` record of the settings store."""

    model_config = _COMMAND_CONFIG

    timeout_s: PositiveInt
    wait_slack_s: NonNegativeInt
    ready_s: PositiveFloat
    shutdown_s: PositiveFloat
    delegate_s: PositiveInt

    @field_validator("timeout_s")
    @classmethod
    def within_run_limit(cls, value: int) -> int:
        from omnimarket.nodes.node_push_validation_effect.models.model_focused_test_run_request import (
            MAX_TIMEOUT_SECONDS,
        )

        if value > MAX_TIMEOUT_SECONDS:
            raise ValueError("exceeds the focused run limit")
        return value


class ModelCommandTimeoutSeconds(BaseModel):
    """A command deadline in whole seconds."""

    model_config = _COMMAND_CONFIG

    timeout_s: PositiveInt


class ModelCodeEditCommandLimits(BaseModel):
    """The ``code_edit_command_limits`` record of the settings store."""

    model_config = _COMMAND_CONFIG

    delegate_s: PositiveInt
    git_s: PositiveInt
    check_s: CheckDuration


class ModelLaneDispatchCommandLimits(BaseModel):
    """The minimum wait and per-batch budget for lane dispatch."""

    model_config = _COMMAND_CONFIG

    minimum_s: PositiveInt
    calls_per_item: PositiveInt
    overhead_s: NonNegativeInt


class ModelStackCommandLimits(BaseModel):
    """The ``stack_command_limits`` record of the settings store."""

    model_config = _COMMAND_CONFIG

    docker_wait_s: PositiveInt
    engine_s: PositiveInt


class ModelDelegationHookLimits(BaseModel):
    """The ``delegation_hook_limits`` record of the settings store."""

    model_config = _COMMAND_CONFIG

    timeout_s: PositiveFloat
    grace_s: NonNegativeFloat


__all__ = [
    "ModelCheckCeiling",
    "ModelCheckCeilingRequest",
    "ModelCodeEditCommandLimits",
    "ModelCommandTimeout",
    "ModelCommandTimeoutRequest",
    "ModelCommandTimeoutSeconds",
    "ModelDelegationHookLimits",
    "ModelDodVerifyCheckLimits",
    "ModelDodVerifyGateLimits",
    "ModelFillPodLimits",
    "ModelIntegrationPublishLimits",
    "ModelLabWorkCommandLimits",
    "ModelLaneDispatchCommandLimits",
    "ModelPrStateCommandLimits",
    "ModelScmCommandLimits",
    "ModelScmRerunRequestLimits",
    "ModelSprintCloserRunLimits",
    "ModelStackCommandLimits",
    "ModelTestLoopCommandLimits",
    "ModelTicketCommandLimits",
    "ModelWorkLedgerCommandLimits",
]
