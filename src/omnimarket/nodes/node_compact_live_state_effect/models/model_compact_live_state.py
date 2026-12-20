# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of the compact live-state node: its settings, one request and one result (OMN-27699)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ModelCompactLiveStateSettings(BaseModel):
    """Required values of the contract's ``environment`` and ``live_state`` sections."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    active_work_env: str = Field(min_length=1)
    lane_env: str = Field(min_length=1)
    active_work_rows: int = Field(gt=0, strict=True)
    line_max_chars: int = Field(gt=0, strict=True)
    window_hours: int = Field(gt=0, strict=True)
    inbox_cap: int = Field(gt=0, strict=True)
    reader: str = Field(min_length=1)
    reader_kinds: tuple[str, ...] = Field(min_length=1)
    reader_bound_seconds: float = Field(gt=0)
    goal_zero_heading: str = Field(min_length=1)
    open_items_heading: str = Field(min_length=1)

    @classmethod
    def from_contract(
        cls, contract: Mapping[str, Any]
    ) -> ModelCompactLiveStateSettings:
        """The settings from a parsed contract; a missing or invalid value fails validation."""
        env = contract["environment"]
        section = contract["live_state"]
        if not isinstance(env, Mapping) or not isinstance(section, Mapping):
            raise ValueError("environment and live_state must be mappings")
        return cls.model_validate(
            {
                "active_work_env": env["active_work_path"],
                "lane_env": env["orchestrator_lane"],
                **section,
            }
        )


class ModelCompactLiveStateRequest(BaseModel):
    """The contract's settings and the inputs as the caller gave them; an empty string means unset."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    settings: ModelCompactLiveStateSettings
    active_work_path: str
    orchestrator_lane: str
    now: datetime = Field(description="The read time, timezone-aware UTC.")


class ModelCompactLiveStateResult(BaseModel):
    """Each line is a heading (``True``, printed after the caller's prefix) or an item."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: tuple[tuple[bool, str], ...]

    def render(self, prefix: str) -> str:
        """The printed text: headings after ``prefix``, items indented by two spaces."""
        return "".join(
            f"{prefix} {text}\n" if heading else f"  {text}\n"
            for heading, text in self.lines
        )
