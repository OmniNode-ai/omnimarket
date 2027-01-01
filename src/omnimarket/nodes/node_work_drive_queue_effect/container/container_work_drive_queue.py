# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which implementations answer the queue handler's protocols in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_work_queue import (
    LEASE_TTL_SECONDS,
    live_store,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ModelLaneQueueLine,
    split_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    head_delivers_reader,
)
from omnimarket.nodes.node_umbrella_ticket_compute.container.container_umbrella_ticket_compute import (
    read_umbrella_tickets,
)

CONTRACT_SECTION: Final = load_packaged_contract_section
HEAD_DELIVERS_SOURCE: Final = head_delivers_reader
LANE_LINE: Final = ModelLaneQueueLine
LEASE_TTL: Final = LEASE_TTL_SECONDS
QUEUE_STORE_SOURCE: Final = live_store
SPLIT_LINES: Final = split_lines
UMBRELLA_TICKETS: Final = read_umbrella_tickets
WORK_QUEUE: Final = HandlerFloorFillWorkQueue

__all__ = [
    "CONTRACT_SECTION",
    "HEAD_DELIVERS_SOURCE",
    "LANE_LINE",
    "LEASE_TTL",
    "QUEUE_STORE_SOURCE",
    "SPLIT_LINES",
    "UMBRELLA_TICKETS",
    "WORK_QUEUE",
]
