# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the start check of a lab dev update (OMN-28116)."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)


class ModelLabUpdateStartCheckRequest(BaseModel):
    """The hosts an update needs, the readings heard of the pool, and the time they are judged at."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    advertisements: tuple[ModelHostCapacityAdvertisement, ...]
    hosts: tuple[str, ...] = Field(min_length=1)
    evaluated_at: AwareDatetime


class ModelLabUpdateStartVerdict(BaseModel):
    """One named host: whether it lets the update start, and what was read of it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host_name: str
    admits: bool
    reason: str = ""
    cpu_psi_avg60: float | None = None
    io_psi_avg60: float | None = None
    load_per_core: float | None = None


class ModelLabUpdateStartCheckResult(BaseModel):
    """``start`` is true only when every named host admits; ``detail`` says why no host was judged."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    start: bool
    verdicts: tuple[ModelLabUpdateStartVerdict, ...] = ()
    detail: str = ""


__all__ = [
    "ModelLabUpdateStartCheckRequest",
    "ModelLabUpdateStartCheckResult",
    "ModelLabUpdateStartVerdict",
]
