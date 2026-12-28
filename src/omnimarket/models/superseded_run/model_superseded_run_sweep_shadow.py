# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The record of one superseded-run sweep run in shadow (OMN-27690).

node_superseded_run_sweep_effect answers it and the landing pass workflow carries it in its result, so it lives here.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelSupersededRunSweepShadowRow(BaseModel):
    """One row of the shadow: the kind and outcome the controller records, and the repository it is about."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str
    outcome: str
    subject: str = ""


class ModelSupersededRunSweepShadowRecord(BaseModel):
    """What the shadow did for one tick. A dry run: a ``cancelled`` row is a run it would have cancelled."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tick: int
    step_key: str
    status: Literal["ran", "not_run", "error"]
    detail: str = ""
    dry_run: bool = True
    repositories: int = Field(default=0, ge=0)
    rows: tuple[ModelSupersededRunSweepShadowRow, ...] = ()
