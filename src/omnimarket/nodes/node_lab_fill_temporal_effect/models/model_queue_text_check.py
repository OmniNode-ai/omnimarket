# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue's offline check sees only text and returns the load's refusal fields."""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_ticket_refusals import (
    ModelQueueTicketRefusal,
)

ParseQueueText = Callable[[str], tuple[dict[str, str], tuple[BaseModel, ...]]]


class ModelQueueTextCheckRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str
    parse: ParseQueueText


class ModelQueueTextCheck(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    read: int
    passed_names: tuple[str, ...]
    refused_names: tuple[str, ...]
    refused: tuple[ModelQueueTicketRefusal, ...]
