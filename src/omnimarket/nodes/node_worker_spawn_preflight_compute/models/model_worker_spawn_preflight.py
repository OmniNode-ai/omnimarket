# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the worker spawn preflight (OMN-26027)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelWorkerSpawnPreflightRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    environment: dict[str, str] = Field(
        description="The environment the worker's hooks will run in, as the spawner will pass it"
    )


class ModelWorkerSpawnRefusal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    variable: str
    reason: str


class ModelWorkerSpawnPreflightResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    admitted: bool
    refusals: tuple[ModelWorkerSpawnRefusal, ...] = ()
    message: str = ""
