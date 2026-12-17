# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The exercise of changed nodes after a build roll (OMN-22478).

For a changed build tag, each merged change whose node declares a ``smoke_request`` gets the command its cell
describes, the service principal staying a ``settings:`` reference. One row per merged change says what became of it.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.integration_reading.model_smoke_trigger import (
    ModelSmokeTriggerResult,
)
from omnimarket.models.model_smoke_request import ModelSmokeRequest


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EnumSmokeExerciseOutcome(StrEnum):
    """What became of one merged change."""

    RAN = "ran"
    NO_RUN_LINE = "no-run-line"
    NO_SMOKE_REQUEST = "no-smoke-request"


class ModelSmokeExerciseChange(_Frozen):
    """One merged change: its node's declared cell (None when none), the payload to send and the run line read after."""

    pr: str = Field(min_length=1)
    node: str = Field(min_length=1)
    smoke_request: ModelSmokeRequest | None
    payload: dict[str, Any]
    run_line: str = ""


class ModelSmokeExerciseRequest(_Frozen):
    """The build tag now running, the one before it and the merged changes."""

    build_tag: str = Field(min_length=1)
    previous_build_tag: str = Field(min_length=1)
    changes: tuple[ModelSmokeExerciseChange, ...]
    correlation_id: str = Field(min_length=1)


class ModelSmokeExerciseRow(_Frozen):
    """One row per merged change."""

    pr: str
    node: str
    outcome: EnumSmokeExerciseOutcome
    detail: str = ""


class ModelSmokeExerciseResult(_Frozen):
    """Whether the tag changed, the commands to publish and the rows to write."""

    exercised: bool
    commands: tuple[ModelSmokeTriggerResult, ...]
    rows: tuple[ModelSmokeExerciseRow, ...]


__all__ = [
    "EnumSmokeExerciseOutcome",
    "ModelSmokeExerciseChange",
    "ModelSmokeExerciseRequest",
    "ModelSmokeExerciseResult",
    "ModelSmokeExerciseRow",
]
