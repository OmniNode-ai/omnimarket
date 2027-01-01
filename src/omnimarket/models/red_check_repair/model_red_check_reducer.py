# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reducer's input and folded state."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from omnimarket.models.red_check_repair.model_red_check_observation import (
    ModelRedCheckObservation,
)
from omnimarket.models.red_check_repair.model_red_check_repair_request import (
    ModelRedCheckRepairRequest,
)

RedCheckOutcome = Literal[
    "repaired",
    "not_red",
    "no_files",
    "route_missing",
    "tries_exhausted",
    "push_failed",
    "reading_refused",
    "step_failed",
]


class ModelRedCheckReducerRequest(BaseModel):
    """The run and every observation so far."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run: ModelRedCheckRepairRequest
    observations: tuple[ModelRedCheckObservation, ...] = ()


class ModelRedCheckState(BaseModel):
    """The state the observations fold to."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: str
    terminal: bool
    outcome: RedCheckOutcome | None = None
    tries: int = 0
    next_backend_id: str = ""
    failure: str = ""
    writable: tuple[str, ...] = ()
    context: tuple[str, ...] = ()
    changed_paths: tuple[str, ...] = ()
    head_sha: str = ""
    backends_used: tuple[str, ...] = ()
    detail: str = ""
