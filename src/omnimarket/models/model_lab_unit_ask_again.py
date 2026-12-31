# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_lab_unit_ask_again."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelNodeLabUnitAskAgainRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sent_start_now: str | None
    on_completed_topic: bool
    unit_sent: str
    unit_answered: str
    host_sent: str
    target_answered: str
    host_answered: str
    status: str
    refusal: str | None
    exit_code: int | None


class ModelNodeLabUnitAskAgainResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ask_again: bool
