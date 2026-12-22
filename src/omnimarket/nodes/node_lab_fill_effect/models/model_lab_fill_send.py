# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The send step of one lab-fill lane as one operation: render the brief, check it, launch (OMN-23277).

This replaces lab-fill.js's laneTask, dispatchCommand and send job. The result is the launch result, so a caller
reads one shape whether the lane was sent, refused by the brief check, or stopped by the send gate.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from omnimarket.handlers.rules_lab_fill_closer import CLOSER_EXEMPT_KINDS

from .model_lab_fill_send_gate import DEFAULT_FACT_HOSTS, DEFAULT_FROZEN_REPOS

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class ModelLabFillSendRequest(BaseModel):
    """One planned lane: its item and render config, and where its brief and facts are read."""

    model_config = _FROZEN

    # A ModelLabFillLaneRenderRequest (owned by node_lab_fill_plan_compute) held as its dict form; the send handler
    # validates it. A model is dumped on the way in, and JSON text parses to the dict (a ``BaseModel | dict`` union
    # read a JSON object as an empty BaseModel, so the render request lost its item and config).
    render: dict[str, Any]
    brief_dir: str
    ledger_path: str
    approved_work_path: str = ""
    operator_id: str = ""
    window_end_epoch_s: int | None = None
    lanes_left: int = Field(default=1, ge=1)
    watcher_state_path: str = ""
    closer_exempt_kinds: tuple[str, ...] = CLOSER_EXEMPT_KINDS
    fact_hosts: tuple[str, ...] = DEFAULT_FACT_HOSTS
    needs_hosts: tuple[str, ...] = ()
    host_reach: Mapping[str, tuple[str, ...]] = Field(default_factory=dict)
    # OMN-27371: repo -> destination for repositories ruled no-new-work.
    frozen_repos: Mapping[str, str] = Field(
        default_factory=lambda: dict(DEFAULT_FROZEN_REPOS)
    )

    @field_validator("render", mode="before")
    @classmethod
    def _render_as_dict(cls, value: object) -> object:
        return value.model_dump() if isinstance(value, BaseModel) else value
