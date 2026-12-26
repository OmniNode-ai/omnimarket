# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the recorder is asked to run, and what it published (OMN-28442)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.criterion_reading.model_recorded_check_run import (
    ModelRecordedCheckRun,
)


class ModelLabCheckRecordRequest(BaseModel):
    """One lab check of one ticket's contract, at one revision of one checkout on this host."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str = Field(min_length=1)
    repo_dir: Path = Field(description="The repository's clone on this host.")
    revision: str = Field(description="The full 40-character sha the check runs at.")
    evidence_id: str | None = Field(
        default=None, description="Needed when the contract holds several lab checks."
    )
    bus_lane: str | None = Field(default=None)
    kafka_bootstrap: str | None = Field(default=None)


class ModelLabCheckRecordResult(BaseModel):
    """The published runs: one per label the contract binds the check to, all with one exit code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    runs: tuple[ModelRecordedCheckRun, ...] = Field(min_length=1)
