# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract's ``runtime`` block of scenario R1 (OMN-27762)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_delegation_scenario import (
    SCENARIO_ID_PATTERN,
    EnumScenarioCadence,
)


class ModelScenarioR1Runtime(BaseModel):
    """The contract's ``runtime`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    home_env: str = Field(min_length=1)
    ledger_append_command_env: str = Field(min_length=1)
    ledger_append_timeout_seconds: int = Field(ge=1)
    host_env: str = Field(min_length=1)
    bus_emit_command_env: str = Field(min_length=1)
    event_journal_relpath: str = Field(min_length=1)
    bus_emit_timeout_seconds: int = Field(ge=1)
    scenario_id: str = Field(pattern=SCENARIO_ID_PATTERN)
    cadence: EnumScenarioCadence
    ticket: str = Field(pattern=r"^OMN-\d+$")
    lane: str = Field(min_length=1)
    actor: str = Field(min_length=1)
    work_relpath: str = Field(min_length=1)
    onex_command: tuple[str, ...] = Field(min_length=1)
    command_timeout_seconds: int = Field(ge=1)
    provider: str = Field(min_length=1)
    provider_host: str = Field(min_length=1)
    key_env: str = Field(min_length=1)
    model_env: str = Field(min_length=1)
    #: The settings overlay (OMN-23602), relative to the node directory: where each setting is found by existing name.
    settings_overlay_relpath: str | None = None
    omninode_domains: tuple[str, ...] = Field(min_length=1)
    delegate_task_type: str = Field(min_length=1)
    delegate_prompt: str = Field(min_length=1)
    #: Transport flags of the delegation: a customer machine runs it in process, with no shared bus.
    delegate_args: tuple[str, ...] = ()
    #: Pauses before each repeat of a delegation every attempt of which the provider rate limited.
    throttle_backoff_seconds: tuple[int, ...] = ()
