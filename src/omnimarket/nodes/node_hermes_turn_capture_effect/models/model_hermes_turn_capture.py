# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One capture request and its counts."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelEventBusDeclaration(BaseModel):
    """The contract's ``event_bus`` section as far as this node reads it."""

    model_config = ConfigDict(frozen=True)

    publish_topics: tuple[str, ...] = Field(min_length=1)


class ModelHermesTurnCaptureCommand(BaseModel):
    """Capture the finished turns not yet published from one host-local store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    store_path: str = Field(min_length=1)
    state_path: str = Field(min_length=1)
    host: str = Field(min_length=1)
    dry_run: bool = False


class ModelHermesTurnCaptureResult(BaseModel):
    """IDs include dry runs; published counts acknowledged sends."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_ids: tuple[UUID, ...]
    events_published: int = Field(ge=0)
    open_sessions: int = Field(ge=0)
