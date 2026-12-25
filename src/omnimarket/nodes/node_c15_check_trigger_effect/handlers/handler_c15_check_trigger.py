# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Publish one C15 chain canary check command per tick (OMN-26963).

The consumer is omnibase_infra's node_chain_canary_check_effect, which subscribes to the command topic and runs the
probe; it answers on its own terminal topic. This handler only sends the command, so a tick that publishes nothing is a
refusal the caller reads, never a pass.
"""

from __future__ import annotations

import uuid
from pathlib import Path

import yaml

from omnimarket.nodes.node_c15_check_trigger_effect.models.model_c15_check_trigger import (
    ModelC15CheckCommand,
    ModelC15CheckTriggerRequest,
    ModelC15CheckTriggerResult,
)
from omnimarket.nodes.node_c15_check_trigger_effect.protocols.protocol_c15_command_publisher import (
    ProtocolC15CommandPublisher,
)

COMMAND_EVENT_TYPE = "platform.chain-canary-check"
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


class HandlerC15CheckTrigger:
    """Send the C15 check command through the injected publisher."""

    def __init__(
        self, publisher: ProtocolC15CommandPublisher, *, topic: str | None = None
    ) -> None:
        self._publisher = publisher
        self._topic = topic or command_topic()

    def handle(
        self, request: ModelC15CheckTriggerRequest
    ) -> ModelC15CheckTriggerResult:
        command = ModelC15CheckCommand(
            probe_url=request.probe_url,
            tenant=request.tenant,
            task_type=request.task_type,
            budget_ms=request.budget_ms,
            terminal_bootstrap_servers=request.terminal_bootstrap_servers,
            quarantine_bootstrap_servers=request.quarantine_bootstrap_servers,
            projection_dsn_env=request.projection_dsn_env,
            ledger_dsn_env=request.ledger_dsn_env,
            expected_ledger_hops=request.expected_ledger_hops,
            deploy_agent_url=request.deploy_agent_url,
            deploy_wait_seconds=request.deploy_wait_seconds,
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
        return ModelC15CheckTriggerResult(
            published=accepted,
            topic=self._topic,
            event_id=event_id if accepted else "",
            reason="" if accepted else "the bus refused the command",
        )


__all__ = ["COMMAND_EVENT_TYPE", "HandlerC15CheckTrigger", "command_topic"]
