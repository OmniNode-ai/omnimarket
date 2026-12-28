# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One evidence item sent to a lab host, and the reading that job answers (OMN-28460)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelLabItemJob(BaseModel):
    """What the verifier asks a lab host to run: one item at one contract revision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    work_unit_id: str = Field(..., min_length=8, max_length=64)
    ticket_id: str = Field(..., min_length=1)
    item_id: str = Field(..., min_length=1)
    repo: str = Field(..., min_length=1)
    commit_sha: str = Field(..., min_length=40)
    argv: tuple[str, ...] = Field(..., min_length=1)
    need_tools: tuple[str, ...] = Field(..., min_length=1)
    lane: str = Field(..., min_length=1)


class ModelLabItemReading(BaseModel):
    """The last output line of the job: what it read, and of exactly what."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    item_id: str
    contract_sha: str
    verdict: Literal["VERIFIED", "FAILED", "SKIPPED", "NON_PROBATIVE"]


__all__ = ["ModelLabItemJob", "ModelLabItemReading"]
