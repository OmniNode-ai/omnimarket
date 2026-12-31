# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_red_answer_compute."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelRedAnswerComputeRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    red_end: str
    pending_starts: tuple[str, ...]


class ModelRedAnswerComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    red_answered_by_later_pending: bool
