# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the collaborator instruction send tick (OMN-27637)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelCollaboratorInstructionSendSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_: str = Field(alias="schema")
    ticket: str
    lane: str
    actor: str
    model: str
    instruction_kind: str = Field(min_length=1)
    unanswered_window_seconds: int = Field(ge=1)
    lookback_hours: int = Field(ge=1)
    operator_principals: tuple[str, ...] = Field(min_length=1)
    collaborators: dict[str, str]
    ledger_page_size: int = Field(ge=1)
    ledger_max_pages: int = Field(ge=1)
    ledger_page_timeout_seconds: int = Field(ge=1)
    ledger_read_command_env: str
    ledger_append_command_env: str
    ledger_host_env: str
    appender_timeout_seconds: int = Field(ge=1)


class ModelInstructionDecision(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    instruction_id: str
    action: str  # sent | skip
    reason: str


class ModelPlannedSend(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    instruction_id: str
    collaborator: str
    channel: str
    text: str
    idempotency_key: str


class ModelCollaboratorInstructionSendRequest(BaseModel):
    """The rows one tick read, the settings and the time; the handler decides and reads nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: tuple[str, ...]
    now: str = Field(description="UTC stamp of the tick.")
    settings: ModelCollaboratorInstructionSendSettings


class ModelCollaboratorInstructionSendResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    decisions: tuple[ModelInstructionDecision, ...] = ()
    sends: tuple[ModelPlannedSend, ...] = ()
