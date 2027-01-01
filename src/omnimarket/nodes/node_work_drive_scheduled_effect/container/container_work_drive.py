# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which implementations answer the handler's protocols in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_pr_state_read_effect.handlers.handler_pr_state_page_source import (
    HandlerPrStatePageSource,
    open_projection_client,
)
from omnimarket.nodes.node_work_drive_compute.handlers.handler_work_drive_compute import (
    HandlerWorkDriveCompute,
)
from omnimarket.nodes.node_work_drive_scheduled_effect.protocols.protocol_work_drive_compute import (
    ProtocolWorkDriveCompute,
)

OPEN_CLIENT: Final = open_projection_client
PAGE_SOURCE: Final = HandlerPrStatePageSource
# One instance: the compute keeps nothing between calls.
WORK_DRIVE_COMPUTE: Final[ProtocolWorkDriveCompute] = HandlerWorkDriveCompute()

__all__ = [
    "OPEN_CLIENT",
    "PAGE_SOURCE",
    "WORK_DRIVE_COMPUTE",
]
