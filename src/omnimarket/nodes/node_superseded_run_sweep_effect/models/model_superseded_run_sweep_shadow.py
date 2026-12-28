# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Inputs of the sweep's shadow step (OMN-27690)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelSweepShadowStepInput(BaseModel):
    """What the landing pass writes on the step's stdin; only the tick and the step key are read."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    tick: int
    step_key: str = Field(min_length=1)


class ModelSweepShadowTickCommand(BaseModel):
    """The parts of the controller's installed ``tick_command.json`` the shadow reads."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    state_dir: str = Field(min_length=1)
    env: dict[str, str] = Field(default_factory=dict)
    env_files: tuple[str, ...] = ()
