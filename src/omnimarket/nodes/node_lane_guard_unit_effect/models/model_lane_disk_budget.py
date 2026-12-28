# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and result of one size check over the guarded lanes of a host (OMN-28680)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumLaneDiskBudgetState(StrEnum):
    UNDER = "under"
    WARNED = "warned"
    STOPPED = "stopped"
    STILL_RUNNING = "still_running"
    UNREAD = "unread"


class ModelLaneDiskBudgetDeclaration(BaseModel):
    """The contract's ``disk_budget`` block: whose name the rows carry and how they are written."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str
    ticket: str
    ledger_append_command_env: str
    ledger_append_timeout_seconds: int = Field(gt=0)
    host_name_env: str
    store_snapshot_root: str = Field(
        description="The host's kept copy of the settings store."
    )
    stop_poll_seconds: float = Field(gt=0)


class ModelLaneDiskBudgetRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    host_name: str = Field(min_length=1)
    state_dir: str = Field(
        min_length=1, description="Where the units already told are remembered."
    )
    dry_run: bool = Field(
        default=False, description="Read only: tell nobody, stop nothing."
    )


class ModelLaneDiskReading(BaseModel):
    """What one guarded unit's own folders held, and what was done about it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: str
    lane: str
    state: EnumLaneDiskBudgetState
    held_bytes: int = 0
    limit_bytes: int
    largest: str = Field(default="", description="The direct entry that holds most.")
    folders: tuple[str, ...] = ()
    record_named: bool = Field(
        default=False, description="The unit's end record names the cause disk_budget."
    )
    why: str = ""


class ModelLaneDiskBudgetResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    host_name: str
    limited: bool = Field(
        description="False when the settings store holds no row for the host."
    )
    why: str = ""
    readings: tuple[ModelLaneDiskReading, ...] = ()
    errors: tuple[str, ...] = ()
