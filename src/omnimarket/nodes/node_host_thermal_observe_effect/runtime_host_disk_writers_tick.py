# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_host_thermal_observe_effect.runtime_host_disk_writers_tick``: the entry point of
the host disk writers unit (OMN-24239). The pass is in handlers/handler_host_disk_writers.py."""

from __future__ import annotations

from omnimarket.nodes.node_host_thermal_observe_effect.handlers.handler_host_disk_writers import (
    HandlerHostDiskWriters,
    disk_writers_pass,
)

if __name__ == "__main__":
    raise SystemExit(disk_writers_pass(HandlerHostDiskWriters()))
