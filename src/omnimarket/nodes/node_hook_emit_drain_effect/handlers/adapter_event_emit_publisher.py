# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publish one journal record through node_event_emit_effect's handler, raising when it is not confirmed (OMN-27480)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    ModelEmitRequest,
)
from omnimarket.nodes.node_hook_emit_drain_effect.models import ModelHookJournalRecord

#: Payload key carrying the instant the hook fired, as distinct from the instant it is published.
FIRE_TIME_KEY = "hook_fired_at"


class _Published(Protocol):
    published: bool


class _EmitHandler(Protocol):
    def handle(self, request: ModelEmitRequest) -> _Published: ...


class UnconfirmedPublishError(RuntimeError):
    """The emit handler accepted the request without confirming a publish."""


def build_publisher(
    handler: _EmitHandler,
) -> Callable[[ModelHookJournalRecord], None]:
    def publish(record: ModelHookJournalRecord) -> None:
        payload = dict(record.payload)
        payload[FIRE_TIME_KEY] = record.queued_at.isoformat()
        result = handler.handle(
            ModelEmitRequest(
                event_type=record.event_type,
                payload=payload,
                correlation_id=record.correlation_id,
            )
        )
        if not result.published:
            raise UnconfirmedPublishError(record.event_id)

    return publish
