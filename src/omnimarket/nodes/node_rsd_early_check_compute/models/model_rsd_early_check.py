# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Start papers of one job and what a check before the start says about them (OMN-28584).

Every field of the papers may be absent, and absent is a value of its own: nothing is fetched and
no newer copy stands in for a missing one.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.model_rsd_start_papers import (
    EnumEarlyQuestion,
    EnumEarlyVerdict,
    EnumWorkKind,
    ModelBaseControl,
    ModelEarlyFinding,
    ModelStartPapers,
)


class ModelEarlyCheckResult(BaseModel):
    """Findings only: no overall verdict, and the job's claim is returned as it was read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    claimed_labels: tuple[str, ...] = ()
    findings: tuple[ModelEarlyFinding, ...]


__all__ = [
    "EnumEarlyQuestion",
    "EnumEarlyVerdict",
    "EnumWorkKind",
    "ModelBaseControl",
    "ModelEarlyCheckResult",
    "ModelEarlyFinding",
    "ModelStartPapers",
]
