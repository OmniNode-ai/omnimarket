# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and result for the finish-or-port verdict on a change aimed at a frozen repository."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EnumChangeVerdict(StrEnum):
    FINISH = "FINISH"
    MOVE_TO_MARKET = "PORT"


class ModelChangedFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    status: Literal["added", "modified", "deleted", "renamed"]
    added: int = Field(ge=0)
    deleted: int = Field(ge=0)


class ModelFrozenRepoChangeRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ruling_time: str  # ISO-8601 UTC, the amending ruling's timestamp
    pull_request_open: bool
    opened_at: str | None = None  # ISO-8601 UTC, when the open pull request was opened
    files: tuple[ModelChangedFile, ...]


class ModelFrozenRepoChangeResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumChangeVerdict
    reasons: tuple[str, ...]
