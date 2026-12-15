# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local-file bus-read scan (OMN-26316): the source files that read a local file where a bus read exists, against a shrink-only list."""

from omnimarket.nodes.node_local_file_bus_read_scan_effect.handlers.handler_local_file_bus_read_scan import (
    HandlerLocalFileBusReadScan,
)


class NodeLocalFileBusReadScanEffect(HandlerLocalFileBusReadScan):
    """ONEX entry-point wrapper for HandlerLocalFileBusReadScan."""


__all__ = ["HandlerLocalFileBusReadScan", "NodeLocalFileBusReadScanEffect"]
