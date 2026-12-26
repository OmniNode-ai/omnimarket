# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of one capture pass over an OpenJarvis traces database."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumJarvisTurnCaptureStatus(StrEnum):
    OK = "ok"
    DATABASE_UNREADABLE = "database_unreadable"
    POSITION_UNREADABLE = "position_unreadable"
    PUBLISH_REFUSED = "publish_refused"


class ModelJarvisTurnCaptureSettings(BaseModel):
    """What the node's contract declares: the publish topic and the defaults of an unset request field."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(min_length=1)
    database_path: str = Field(min_length=1)
    position_path: str = Field(min_length=1)
    max_turns_per_run: int = Field(ge=1)


class ModelJarvisTurnCaptureRequest(BaseModel):
    """One pass. Every unset field takes the contract's default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    database_path: str | None = None
    position_path: str | None = None
    max_turns: int | None = Field(default=None, ge=1)


class ModelJarvisTurnCaptureResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: EnumJarvisTurnCaptureStatus
    published: int = 0
    turn_ids: tuple[str, ...] = ()
    event_ids: tuple[str, ...] = ()
    detail: str = ""


__all__: list[str] = [
    "EnumJarvisTurnCaptureStatus",
    "ModelJarvisTurnCaptureRequest",
    "ModelJarvisTurnCaptureResult",
    "ModelJarvisTurnCaptureSettings",
]
