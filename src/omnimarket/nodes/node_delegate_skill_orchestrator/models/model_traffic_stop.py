# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed setting and ledger hold of the delegation traffic stop (OMN-28808)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelTrafficStopConfig(BaseModel):
    """The contract's ``delegation_traffic_stop`` block, or the settings record that replaces it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # The surface a stopping HOLD names; empty means this deployment checks for no stop.
    surface: str = Field(strict=True)
    # Caller lanes starting with one of these are not held.
    passed_lane_prefixes: tuple[str, ...]
    read_timeout_seconds: int = Field(strict=True, ge=1)
    reading_max_age_seconds: int = Field(strict=True, ge=1)


class ModelTrafficStopHold(BaseModel):
    """One ledger HOLD in force on a surface, as the ledger's holds answer states it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    hold_id: str = Field(min_length=1)
    by: str
    surface: str | None = None
    until: str | None = None


class ModelTrafficStopRequest(BaseModel):
    """The lane that asks to delegate; None when the request names none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    caller_lane: str | None = None


class ModelTrafficStopVerdict(BaseModel):
    """The refusal text of a held request; None when the request may run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    refusal: str | None = None


__all__ = [
    "ModelTrafficStopConfig",
    "ModelTrafficStopHold",
    "ModelTrafficStopRequest",
    "ModelTrafficStopVerdict",
]
