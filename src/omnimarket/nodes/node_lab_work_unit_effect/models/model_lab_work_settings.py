# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's record of node_lab_work_unit_effect (OMN-28167)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
)

NODE_NAME = "node_lab_work_unit_effect"


class ModelLabWorkSettings(BaseModel):
    """What the store holds for a lab work unit. A key the record does not hold limits nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The most file entries the temp folder of one test run may hold.
    file_entry_budget: int | None = Field(default=None, gt=0, strict=True)
    #: The folder on the host's declared RAM mount that a run's temp folder and
    #: package environment go under. Unset: every run uses the drive.
    ram_root: str | None = Field(default=None, pattern=r"^/.+$")
    #: The most bytes one run may hold under ``ram_root``. Unset: no run uses RAM.
    ram_share_bytes: int | None = Field(default=None, gt=0, strict=True)


class ModelLabWorkRam(BaseModel):
    """The stored RAM root and per-run share, both held."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    root: str
    share_bytes: int = Field(..., gt=0)


class ModelLabWorkProcessRequest(BaseModel):
    """One unit's command, ready to start in its work tree."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    argv: tuple[str, ...] = Field(..., min_length=1)
    tree: Path
    env: dict[str, str]
    #: The run's temp folder on the drive, already in ``env``.
    drive_tmp: Path
    log: Path
    #: Holds the bare caches and work trees, the only copy of a run's work.
    work_root: Path
    kind: str
    code_draft: bool
    test_run: bool
    timeout_seconds: int
    file_entry_budget: int | None
    budget_poll_seconds: float
    budget_exceeded_reason: str
    ram: ModelLabWorkRam | None


class ModelLabWorkProcessResult(BaseModel):
    """How the command ended. ``started`` is False only when nothing was run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: EnumLabWorkUnitStatus
    started: bool
    exit_code: int | None = None
    duration_seconds: float = 0.0
    detail: str = ""


class ModelLabWorkRamRequest(BaseModel):
    """What one run asks the RAM mount for, and the host files that answer it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ram: ModelLabWorkRam
    argv: tuple[str, ...]
    run_key: str
    kind: str
    restartable: bool
    work_root: Path


class ModelLabWorkRamGrant(BaseModel):
    """The RAM folder a run got, or why it has none.

    ``folder`` set: the run uses it. ``refusal`` set: the run must not start.
    Neither: the run uses the drive, and ``word`` says why.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    folder: Path | None = None
    lock_fd: int | None = None
    word: str = ""
    refusal: str = ""
    share_bytes: int = 0
    #: The unit whose memory limit was raised by the share; empty when none was.
    grown_unit: str = ""
    #: The command with its lane guard's memory limit raised by the share; empty
    #: when the command names no lane guard.
    argv: tuple[str, ...] = ()


__all__ = [
    "NODE_NAME",
    "ModelLabWorkProcessRequest",
    "ModelLabWorkProcessResult",
    "ModelLabWorkRam",
    "ModelLabWorkRamGrant",
    "ModelLabWorkRamRequest",
    "ModelLabWorkSettings",
]
