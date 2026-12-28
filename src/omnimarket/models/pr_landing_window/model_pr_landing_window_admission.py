# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The facts a window send rests on: stored with the grant at issue, read again before the send."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelPrLandingWindowAdmission(BaseModel):
    """One reading of the admission facts. ``None`` is an unread fact, never a good one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    head_sha: str | None
    base_ref: str | None
    base_sha: str | None
    dispatch_pending: bool | None
    goal_verdict: str | None
    holds: tuple[str, ...] | None
    kill_switch: bool | None
    mode: str | None
    proof_head_sha: str | None
