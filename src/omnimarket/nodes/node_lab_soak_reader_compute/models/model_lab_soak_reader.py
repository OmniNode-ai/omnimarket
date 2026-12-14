# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the lab soak reader (OMN-27237, plan T3 AC2)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelLabSoakObservation(BaseModel):
    """One reading of the soak slot: its health, its checks and the digests it was running."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    observed_at: int
    containers_healthy: bool
    checks_green: bool
    digests: tuple[str, ...]


class ModelLabSoakReaderRequest(BaseModel):
    """The release digests under soak, when they started, and what was observed (epoch seconds)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    digests: tuple[str, ...]
    started_at: int
    now: int
    telemetry_gap_seconds: int
    observation_max_age_seconds: int
    observations: tuple[ModelLabSoakObservation, ...]


class ModelLabSoakReaderResult(BaseModel):
    """Continuous healthy hours since the last break, and what the last break was."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hours: float
    reset_reason: str = ""
    reset_at: int = 0
