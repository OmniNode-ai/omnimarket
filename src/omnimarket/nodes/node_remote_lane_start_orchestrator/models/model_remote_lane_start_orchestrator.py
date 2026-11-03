# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, result and overlay of the lane start orchestrator.

The overlay is the ``remote_lane_start`` document; the start effect reads its own keys of the
same file. Every key is required: a key no overlay supplies refuses naming it.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

OVERLAY_ID = "remote_lane_start"

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class EnumRemoteLaneStartStatus(StrEnum):
    """How one lane start ended; the leader's exit code is derived from it."""

    DONE = "done"
    LANE_ERROR = "lane-error"
    UNSUPPORTED_SHAPE = "unsupported-shape"
    UNPLACED = "no-host"
    REPO_UNRESOLVED = "repo-unresolved"
    CLAIM_REFUSED = "claim-refused"
    ALREADY_CLAIMED = "already-claimed"
    SETUP_FAILED = "setup-failed"
    START_FAILED = "start-failed"
    START_UNRESOLVED = "start-unresolved"
    STOPPED = "stopped"
    STOP_REFUSED = "stop-refused"


class ModelRemoteLaneStartOverlay(BaseModel):
    """``remote_lane_start.*`` keys the orchestrator reads."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    ledger_path: str = Field(min_length=1)
    supported_engines: tuple[str, ...] = Field(min_length=1)
    supported_placements: tuple[str, ...] = Field(min_length=1)
    poll_interval_seconds: float = Field(gt=0)
    writer_principal: str = Field(min_length=1)
    requesting_host: str = Field(min_length=1)
    claim_actor: str = Field(min_length=1)
    claim_displaces: str = Field(min_length=1)
    claim_est_hours: int = Field(gt=0)
    # The exit code the leader returns per status, by status value.
    exit_codes: dict[str, int] = Field(min_length=1)
    # The argv prefix of the ledger writer and the file the append effect deduplicates against.
    ledger_command: tuple[str, ...] = Field(min_length=1)
    # The directory holding a lane's queued rows, one file per run id.
    outbox_dir: str = Field(min_length=1)
    # The pool snapshot the placement reader publishes (the pool adapter reads it).
    pool_snapshot_path: str = Field(min_length=1)

    @field_validator("exit_codes")
    @classmethod
    def _every_status_has_an_exit_code(cls, value: dict[str, int]) -> dict[str, int]:
        missing = sorted(
            s.value for s in EnumRemoteLaneStartStatus if s.value not in value
        )
        if missing:
            raise ValueError(f"exit_codes is missing {missing}")
        return value


class ModelRemoteLaneStartRunRequest(BaseModel):
    """One lane to start: who it is, what it runs and where it may run."""

    model_config = _FROZEN

    lane: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    attempt: int = Field(ge=1)
    key: str = Field(min_length=1)
    ticket: str = Field(min_length=1)
    parent: str | None = None
    # The host-engine id placement judges (for example claude_sonnet) and the model the engine runs.
    engine: str = Field(min_length=1)
    model: str = Field(min_length=1)
    placement: str = "lab"
    repo: str = Field(min_length=1)
    owner: str = Field(min_length=1)
    ref: str | None = None
    sha: str | None = None
    brief_path: str = Field(min_length=1)
    pinned_host: str | None = None


class ModelRemoteLaneStartRunResult(BaseModel):
    """What the lane start did: the status, the exit code, the rows and commands, the printed lines."""

    model_config = _FROZEN

    status: EnumRemoteLaneStartStatus
    exit_code: int
    host: str | None = None
    claim_stamp: str | None = None
    terminal_stamp: str | None = None
    terminal_kind: str | None = None
    # Every host command the lane start issued, in order (the transport method names).
    host_commands: tuple[str, ...] = ()
    lines: tuple[str, ...] = ()
    receipt: dict[str, object] = Field(default_factory=dict)
    reason: str | None = None
