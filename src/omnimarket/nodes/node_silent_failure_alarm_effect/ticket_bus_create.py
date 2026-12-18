# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm's production ticket create: lane intake's create over the bus (OMN-27880).

Each call opens the bus, runs ``HandlerLaneIntakeCreate.handle`` against the ticket write node's contract
topics and closes the bus again, so the alarm holds no connection between ticks.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from omnimarket.handlers.handler_lane_intake_create import HandlerLaneIntakeCreate
from omnimarket.handlers.scm.handler_scm_dispatch import ScmBusCaller
from omnimarket.handlers.scm.scm_cli import _open_bus
from omnimarket.handlers.ticket.ticket_cli import load_ticket_topics
from omnimarket.models.model_lane_intake_create import (
    ModelLaneIntakeCreateRequest,
    ModelLaneIntakeCreateResult,
    ModelLaneIntakeCreateSettings,
)

from .models import ModelSilentFailureAlarmOptions


def create_over_bus(
    options: ModelSilentFailureAlarmOptions,
) -> Callable[[ModelLaneIntakeCreateRequest], Awaitable[ModelLaneIntakeCreateResult]]:
    """The create bound to the bus lane and workspace root the alarm's own options name."""

    async def create(
        request: ModelLaneIntakeCreateRequest,
    ) -> ModelLaneIntakeCreateResult:
        bus_opts: dict[str, object] = {
            "omnibase_path": options.job_ticket_omnibase_path,
            "bus": "kafka",
            "bus_lane": options.job_ticket_bus_lane,
            "kafka_bootstrap": None,
        }
        async with _open_bus(bus_opts) as opened:
            handler = HandlerLaneIntakeCreate(
                caller=ScmBusCaller(opened),
                topics=load_ticket_topics(),
                settings=ModelLaneIntakeCreateSettings(
                    timeout_s=options.job_ticket_timeout_s
                ),
            )
            return await handler.handle(request)

    return create
