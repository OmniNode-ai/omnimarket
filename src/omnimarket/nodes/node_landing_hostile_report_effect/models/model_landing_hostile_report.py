# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the landing tick's Hostile Reviewer escalation report (OMN-20910)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ModelLandingHostileReportRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    hostile_now: dict[
        str, dict[str, Any]
    ]  # per PR short key, this tick's decision: ``head_sha``, ``verdict``, ``report``
    memory: dict[
        str, dict[str, Any]
    ]  # the decision's memory per PR; ``reported_head`` is the mark (the result carries the edited copy)
    in_flight: int  # reviewer runs in flight this tick
    slots: int
    node_keys: dict[str, str]  # a PR short key to the node's ``owner/repo#n``
    home_dir: Path
    state_dir: Path


class ModelLandingHostileReportResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    rows: list[dict[str, Any]] = Field(
        default_factory=list
    )  # one decisions row per head
    memory: dict[str, dict[str, Any]] = Field(
        default_factory=dict
    )  # the request's memory with each head's mark set or given back
