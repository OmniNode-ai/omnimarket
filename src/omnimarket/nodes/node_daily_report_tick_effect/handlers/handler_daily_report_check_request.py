# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Send today's report to the daily report check (OMN-27843).

The consumer is node_daily_report_check_compute, which subscribes to the command topic and answers on its own terminal
topic. This handler only sends the command through the publisher and the topic the container holds; a refused send is
returned to the caller, never read as a sent command.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from omnimarket.nodes.node_daily_report_tick_effect.models.model_daily_report_tick import (
    ModelDailyReportCheckCommand,
    ModelDailyReportCheckRequestSend,
    ModelDailyReportCheckSendResult,
)
from omnimarket.nodes.node_daily_report_tick_effect.protocols.protocol_daily_report_check_publisher import (
    ProtocolDailyReportCheckPublisher,
    ProtocolDailyReportCheckTopic,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

COMMAND_EVENT_TYPE = "omnimarket.daily-report-check-requested"
# A Protocol is the container's service key; it is never instantiated here.
PUBLISHER_PROTOCOL: type[Any] = ProtocolDailyReportCheckPublisher
TOPIC_PROTOCOL: type[Any] = ProtocolDailyReportCheckTopic


class HandlerDailyReportCheckRequest:
    """Send the daily report check command through the container's publisher."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(
        self, request: ModelDailyReportCheckRequestSend
    ) -> ModelDailyReportCheckSendResult:
        publisher: ProtocolDailyReportCheckPublisher = self._container.get_service(
            PUBLISHER_PROTOCOL
        )
        topic: ProtocolDailyReportCheckTopic = self._container.get_service(
            TOPIC_PROTOCOL
        )
        event_id = str(uuid.uuid4())
        accepted = publisher.publish(
            topic=topic.topic,
            event_type=COMMAND_EVENT_TYPE,
            payload=ModelDailyReportCheckCommand(text=request.text).model_dump(),
            event_id=event_id,
            correlation_id=event_id,
        )
        return ModelDailyReportCheckSendResult(
            published=accepted,
            topic=topic.topic,
            event_id=event_id if accepted else "",
            reason="" if accepted else "the bus refused the command",
        )


__all__ = [
    "COMMAND_EVENT_TYPE",
    "PUBLISHER_PROTOCOL",
    "TOPIC_PROTOCOL",
    "HandlerDailyReportCheckRequest",
]
