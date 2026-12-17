# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The send port of the collaborator instruction tick: the Slack publish node, and an in-memory fake (OMN-27637)."""

from __future__ import annotations

import asyncio
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_slack_publish_effect.handlers.handler_slack_publish_effect import (
    HandlerSlackPublishEffect,
)
from omnimarket.nodes.node_slack_publish_effect.models.model_slack_publish import (
    ModelSlackPublish,
)


class ModelSendOutcome(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    detail: str
    ts: str | None = None


class ProtocolInstructionSender(Protocol):
    def send(self, channel: str, text: str, idempotency_key: str) -> ModelSendOutcome:
        """Send one message to a conversation; the key makes a retry one post."""


class SlackPublishInstructionSender:
    """Sends through node_slack_publish_effect, the messaging node; its durable ledger dedupes by the key."""

    def __init__(self, publisher: HandlerSlackPublishEffect) -> None:
        self._publisher = publisher

    def send(self, channel: str, text: str, idempotency_key: str) -> ModelSendOutcome:
        result = asyncio.run(
            self._publisher.handle(
                ModelSlackPublish(
                    channel=channel,
                    text=text,
                    idempotency_key=idempotency_key,
                    correlation_id=uuid5(NAMESPACE_URL, idempotency_key),
                )
            )
        )
        return ModelSendOutcome(
            ok=result.success, detail=result.error_code or "sent", ts=result.ts
        )


class InMemoryInstructionSender:
    def __init__(self, refuse: str | None = None) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self._refuse = refuse

    def send(self, channel: str, text: str, idempotency_key: str) -> ModelSendOutcome:
        if self._refuse is not None:
            return ModelSendOutcome(ok=False, detail=self._refuse)
        self.sent.append((channel, text, idempotency_key))
        return ModelSendOutcome(ok=True, detail="sent", ts="1.0")
