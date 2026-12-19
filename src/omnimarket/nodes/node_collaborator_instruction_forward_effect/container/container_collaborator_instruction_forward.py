# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Builds the forward handler with its settings and three ports bound (OMN-27769).

The settings are the node's overlay file: no key has a default. A missing or invalid overlay leaves the settings unbound,
which the handler logs once and answers by returning nothing; it sends nothing on a value held in code. A route the overlay names
that the environment does not hold (the ledger read or append command, the channel command) leaves the ports unbound, which
is a failed run event that names it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.nodes.node_collaborator_instruction_forward_effect.adapters.command_channel import (
    CommandCollaboratorChannel,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.handlers.handler_collaborator_instruction_forward import (
    NODE_NAME,
    HandlerCollaboratorInstructionForward,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.models.model_collaborator_forward_overlay import (
    ModelCollaboratorForwardOverlay,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.protocols.protocol_collaborator_channel import (
    ChannelSendError,
    ForwardPorts,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
    build_appender,
    build_row_source,
    process_environment,
)


def create_handler(
    *,
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> HandlerCollaboratorInstructionForward:
    """The handler with its overlay read and its ports built from the routes the overlay names."""
    env = process_environment() if environ is None else environ
    now = clock or (lambda: datetime.now(UTC))
    try:
        declared = ScheduleGate(
            NODE_NAME, model=ModelCollaboratorForwardOverlay, environ=env
        ).declaration()
    except NodeOverlayError:
        declared = None
    if not isinstance(declared, ModelCollaboratorForwardOverlay):
        return HandlerCollaboratorInstructionForward(
            settings=None, ports=None, ports_error="", clock=now
        )
    try:
        ports: ForwardPorts | None = ForwardPorts(
            source=build_row_source(declared.ledger_read, env),
            appender=build_appender(declared.ledger_append, declared.sent_lane, env),
            channel=CommandCollaboratorChannel(declared.channel_route, env),
        )
        error = ""
    except (LedgerRouteError, ChannelSendError) as exc:
        ports, error = None, str(exc)
    return HandlerCollaboratorInstructionForward(
        settings=declared, ports=ports, ports_error=error, clock=now
    )


__all__: list[str] = ["create_handler"]
