# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which implementations answer the handler's protocols in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_placement import (
    HostTableError,
    load_host_table,
)
from omnimarket.nodes.node_pr_state_read_effect.handlers.handler_pr_state_page_source import (
    HandlerPrStatePageSource,
    open_projection_client,
)
from omnimarket.nodes.node_work_drive_compute.handlers.handler_work_drive_compute import (
    HandlerWorkDriveCompute,
)
from omnimarket.nodes.node_work_drive_queue_effect.handlers.handler_work_drive_queue import (
    HandlerWorkDriveQueue,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.protocols.protocol_work_drive_compute import (
    ProtocolWorkDriveCompute,
)

CONTRACT_SECTION: Final = load_packaged_contract_section
HOST_TABLE_ERROR: Final = HostTableError
HOST_TABLE_SOURCE: Final = load_host_table
OPEN_CLIENT: Final = open_projection_client
PAGE_SOURCE: Final = HandlerPrStatePageSource
QUEUE_NODE: Final = HandlerWorkDriveQueue


# One instance: the compute keeps nothing between calls.
WORK_DRIVE_COMPUTE: Final[ProtocolWorkDriveCompute] = HandlerWorkDriveCompute()

__all__ = [
    "CONTRACT_SECTION",
    "HOST_TABLE_ERROR",
    "HOST_TABLE_SOURCE",
    "OPEN_CLIENT",
    "PAGE_SOURCE",
    "QUEUE_NODE",
    "WORK_DRIVE_COMPUTE",
]
