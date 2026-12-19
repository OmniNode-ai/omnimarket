# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The three queue-status readings, each written to its own JSON file with produced_at."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelLivenessReading(BaseModel):
    """The automation-liveness projection read; UNKNOWN when it answered no rows or refused."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["OK", "UNKNOWN"]
    reason: str = ""
    process_count: int = Field(default=0, ge=0)
    verdict_counts: dict[str, int] = Field(default_factory=dict)


class ModelDelegationShareReading(BaseModel):
    """Per-lane delegation share over the ledger TERMINAL rows of a window."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    since: str
    lanes: int = Field(ge=0)
    lanes_delegating: int = Field(ge=0)
    lanes_zero_with_reason: int = Field(ge=0)
    lanes_silent: int = Field(ge=0)
    runs_cited: int = Field(ge=0)
    codex_cited: int = Field(default=0, ge=0)
    jev_cited: int = Field(default=0, ge=0)
    nothing_delegated: tuple[str, ...] = ()


class ModelDrainMapReading(BaseModel):
    """One drain-map window read through the reader node's --out file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["OK", "UNKNOWN"]
    hours: int = Field(ge=1)
    source: str = ""
    reason: str = ""
    matched: int = Field(default=0, ge=0)
    elapsed_s: float = Field(default=0.0, ge=0)
    rows_path: str = ""
    rows_bytes: int = Field(default=0, ge=0)


__all__: list[str] = [
    "ModelDelegationShareReading",
    "ModelDrainMapReading",
    "ModelLivenessReading",
]
