# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rerun turn of a landing tick: a rerun of a head a worker pushed to becomes an update-branch."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelFixUpdate(BaseModel):
    """A member head whose cause's fix merged into the member's own base."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head_sha: str
    fix: str


class ModelTurnOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: str = Field(min_length=1)
    detail: str = ""


class ModelRerunTurnRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str = Field(description="rerun or eligibility_rerun")
    row_detail_chars: int = Field(
        ge=1,
        description="How long a decision-log row's detail may be, read from the landing overlay.",
    )
    subject: str = Field(min_length=1)
    head_sha: str | None = None
    live_head: str = ""
    fix_updates: dict[str, ModelFixUpdate] = Field(
        default_factory=dict,
        description="Per watcher key, the fix that merged and the head it was seen for.",
    )
    update_result: ModelTurnOutcome | None = None
    rerun_result: ModelTurnOutcome | None = None


class ModelTurnRow(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    outcome: str
    detail: str


class ModelRerunTurnAnswer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    next_action: Literal["update_branch", "rerun", "done"]
    head_sha: str = ""
    fix: str | None = None
    row: ModelTurnRow | None = None


__all__: list[str] = [
    "ModelFixUpdate",
    "ModelRerunTurnAnswer",
    "ModelRerunTurnRequest",
    "ModelTurnOutcome",
    "ModelTurnRow",
]
