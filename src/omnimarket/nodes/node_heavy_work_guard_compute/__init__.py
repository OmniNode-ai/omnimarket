# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_heavy_work_guard_compute: refuse heavy Bash work above the host's load bar and print the lab command for the directory the command runs in."""

from omnimarket.nodes.node_heavy_work_guard_compute.handlers.handler_heavy_work_guard import (
    HandlerHeavyWorkGuard,
)

__all__ = ["HandlerHeavyWorkGuard"]
