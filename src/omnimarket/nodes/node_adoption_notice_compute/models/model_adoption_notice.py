# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed request and result of the adoption notice decision."""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class ModelMissingChange(BaseModel):
    """A merged change that is not installed."""

    model_config = _FROZEN

    commit: str = Field(min_length=1)
    merged_at: AwareDatetime


class ModelAdoptionNoticeRequest(BaseModel):
    """What is missing, when an install was last tried and what was last warned about."""

    model_config = _FROZEN

    now: AwareDatetime
    window_minutes: int = Field(gt=0)
    missing: tuple[ModelMissingChange, ...] = ()
    last_try: AwareDatetime | None = None
    last_try_error: str | None = None
    last_warned_commits: tuple[str, ...] = ()
    last_warned_error: str | None = None


class ModelAdoptionNoticeResult(BaseModel):
    """Both answers, and the two values the caller stores for the next call."""

    model_config = _FROZEN

    start_install: bool
    warn: bool
    overdue: tuple[str, ...]
    oldest_minutes: int | None
    warned_commits: tuple[str, ...]
    warned_error: str | None


__all__: list[str] = [
    "ModelAdoptionNoticeRequest",
    "ModelAdoptionNoticeResult",
    "ModelMissingChange",
]
