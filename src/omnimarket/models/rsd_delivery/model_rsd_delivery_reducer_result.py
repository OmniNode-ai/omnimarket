# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A state projection, not permission to perform a write."""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict


class ModelStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    event_id: str
    before: str
    trigger: str
    after: str
    source: str


class ModelRsdDeliveryReducerResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    correlation_id: UUID
    evidence_mode: Literal["observation", "simulation"]
    repo: str
    pr: int
    ticket: str
    head_sha: str
    merge_sha: str | None
    worker: str | None
    job_id: str | None
    state: str
    terminal: bool
    repairs: int | None
    failed_check: str | None
    observed_at: AwareDatetime | None
    reason: str
    accepts: tuple[str, ...]
    path: tuple[ModelStep, ...]
