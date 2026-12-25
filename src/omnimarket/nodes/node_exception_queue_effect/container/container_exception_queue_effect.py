# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build exception queue handlers and their dependencies."""

from __future__ import annotations

import os
from pathlib import Path

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.protocols.protocol_ledger_rows_reader import ProtocolLedgerRowsReader

from ..handler import (
    HandlerExceptionCli,
    HandlerExceptionEmit,
    HandlerExceptionQueue,
    HandlerExceptionQueueRead,
    HandlerExceptionResolve,
    HandlerOpenStops,
    HandlerStopEvent,
    state_dir,
)
from ..handlers.handler_andon_ledger_holds import HandlerAndonLedgerHolds
from ..node import NodeExceptionQueueEffect

__all__ = [
    "create_handler_andon_ledger_holds",
    "create_handler_exception_cli",
    "create_handler_exception_emit",
    "create_handler_exception_queue",
    "create_handler_exception_queue_read",
    "create_handler_exception_resolve",
    "create_handler_open_stops",
    "create_handler_stop_event",
    "create_node_exception_queue_effect",
    "exception_queue_repair_lanes",
    "exception_queue_state_dir",
]


def exception_queue_state_dir() -> Path:
    """The queue directory the process environment names."""
    return state_dir()


def exception_queue_repair_lanes() -> dict[str, tuple[str, str]]:
    """Ticket and repo per class, as the bus binding reducer contract declares them for its repair lanes."""
    # Imported here: the bus binding's recovery imports this container at module level.
    from omnimarket.handlers.bus_binding.recovery import settlement_policy

    policy = settlement_policy()
    return {
        cls: (policy.repair_lane_ticket, policy.repair_lane_repo)
        for cls in policy.repair_lane_classes
    }


def create_handler_exception_emit() -> HandlerExceptionEmit:
    return HandlerExceptionEmit()


def create_handler_exception_queue() -> HandlerExceptionQueue:
    return HandlerExceptionQueue()


def create_handler_exception_resolve() -> HandlerExceptionResolve:
    return HandlerExceptionResolve()


def create_handler_stop_event() -> HandlerStopEvent:
    return HandlerStopEvent()


def create_handler_open_stops(
    ledger_reader: ProtocolLedgerRowsReader | None = None,
) -> HandlerOpenStops:
    """Open-stops reads HOLD rows through the ledger reader node; the default runs it under the environment."""
    return HandlerOpenStops(
        ledger_reader=ledger_reader
        if ledger_reader is not None
        else SubprocessLedgerRowsReader(os.environ)
    )


def create_handler_andon_ledger_holds(
    ledger_reader: ProtocolLedgerRowsReader | None = None,
) -> HandlerAndonLedgerHolds:
    return HandlerAndonLedgerHolds(
        ledger_reader=ledger_reader
        if ledger_reader is not None
        else SubprocessLedgerRowsReader(os.environ)
    )


def create_handler_exception_queue_read(
    queue: HandlerExceptionQueue | None = None,
) -> HandlerExceptionQueueRead:
    return HandlerExceptionQueueRead(
        queue=queue if queue is not None else create_handler_exception_queue(),
    )


def create_handler_exception_cli(
    emit: HandlerExceptionEmit | None = None,
    queue: HandlerExceptionQueue | None = None,
    resolve: HandlerExceptionResolve | None = None,
) -> HandlerExceptionCli:
    return HandlerExceptionCli(
        emit=emit if emit is not None else create_handler_exception_emit(),
        queue=queue if queue is not None else create_handler_exception_queue(),
        resolve=resolve if resolve is not None else create_handler_exception_resolve(),
    )


def create_node_exception_queue_effect() -> NodeExceptionQueueEffect:
    return NodeExceptionQueueEffect()
