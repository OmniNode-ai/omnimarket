# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Requests and results of the remote-lane start effect.

One request names one action on the lane's host. The action's own fields are optional
here and required by the action: a request that misses one is refused naming it.
"""

from __future__ import annotations

from enum import StrEnum

from omnibase_spi.contracts.services import ModelLaneHostRef
from pydantic import BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class EnumRemoteLaneStartAction(StrEnum):
    """What the effect does on the lane's host (or, for the receipt, on this one)."""

    PREPARE_WORKTREE = "prepare_worktree"
    START_ENGINE = "start_engine"
    READ_ENGINE_EXIT = "read_engine_exit"
    STOP_ENGINE = "stop_engine"
    READ_LOG_TAIL = "read_log_tail"
    WRITE_RECEIPT = "write_receipt"


class EnumRemoteLaneStartOutcome(StrEnum):
    """How the action ended."""

    OK = "ok"
    FAILED = "failed"
    # The start did not settle within the start timeout: the engine may be running.
    UNRESOLVED = "unresolved"
    REFUSED = "refused"


class ModelRemoteLaneStartRequest(BaseModel):
    """One action on a lane's host."""

    model_config = _FROZEN

    action: EnumRemoteLaneStartAction
    host: ModelLaneHostRef | None = None
    lane: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    # prepare_worktree
    repo: str | None = None
    owner: str | None = None
    sha: str | None = None
    # start_engine
    workdir: str | None = None
    model: str | None = None
    brief_path: str | None = None
    # read_log_tail
    offset: int = Field(default=0, ge=0)
    # write_receipt: the receipt as a JSON text, written under the receipt directory of the overlay
    receipt_json: str | None = None


class ModelRemoteLaneStartResult(BaseModel):
    """The typed answer to one action; failures are results, never exceptions."""

    model_config = _FROZEN

    action: EnumRemoteLaneStartAction
    outcome: EnumRemoteLaneStartOutcome
    registry_root: str | None = None
    workdir: str | None = None
    session_id: str | None = None
    running: bool | None = None
    exit_code: int | None = None
    confirmed: bool | None = None
    lines: tuple[str, ...] = ()
    next_offset: int | None = None
    receipt_path: str | None = None
    error: str | None = None
