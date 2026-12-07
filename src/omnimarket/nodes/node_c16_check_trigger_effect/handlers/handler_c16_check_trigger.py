# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publish one C16 receipt-identity check command per tick (OMN-26963).

The consumer is omnibase_infra's node_c16_receipt_identity_effect, which subscribes to the command topic and runs the
probe; it answers on its own terminal topic. This handler only sends the command, so a tick that publishes nothing is a
refusal the caller reads, never a pass.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import yaml

from omnimarket.nodes.node_c16_check_trigger_effect.models.model_c16_check_trigger import (
    ModelC16CheckCommand,
    ModelC16CheckTriggerRequest,
    ModelC16CheckTriggerResult,
)
from omnimarket.nodes.node_c16_check_trigger_effect.protocols.protocol_c16_command_publisher import (
    ProtocolC16CommandPublisher,
)

COMMAND_EVENT_TYPE = "platform.c16-receipt-identity-check"
_CONTRACT_PATH = Path(__file__).parent.parent / "contract.yaml"


def command_topic() -> str:
    """The one topic the contract declares for the command; no declaration is an error, never a default."""
    contract = yaml.safe_load(_CONTRACT_PATH.read_text(encoding="utf-8"))
    topics = ((contract or {}).get("event_bus") or {}).get("publish_topics") or []
    if len(topics) != 1 or not str(topics[0]).strip():
        raise ValueError(
            f"{_CONTRACT_PATH}: expected one publish topic, found {len(topics)}"
        )
    return str(topics[0])


class HandlerC16CheckTrigger:
    """Send the C16 check command through the injected publisher."""

    def __init__(
        self, publisher: ProtocolC16CommandPublisher, *, topic: str | None = None
    ) -> None:
        self._publisher = publisher
        self._topic = topic or command_topic()

    def handle(
        self, request: ModelC16CheckTriggerRequest
    ) -> ModelC16CheckTriggerResult:
        command = ModelC16CheckCommand(
            base_url=request.base_url,
            credential_ref=request.credential_ref,
            terminal_topic=request.terminal_topic,
            runner_identity=request.runner_identity,
            budget_seconds=request.budget_seconds,
            timeout_seconds=request.timeout_seconds,
        )
        event_id = str(uuid.uuid4())
        accepted = self._publisher.publish(
            topic=self._topic,
            event_type=COMMAND_EVENT_TYPE,
            payload=command.model_dump(),
            event_id=event_id,
            correlation_id=event_id,
        )
        return ModelC16CheckTriggerResult(
            published=accepted,
            topic=self._topic,
            event_id=event_id if accepted else "",
            reason="" if accepted else "the bus refused the command",
        )


__all__ = ["COMMAND_EVENT_TYPE", "HandlerC16CheckTrigger", "command_topic"]
